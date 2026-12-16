"""多引擎翻译模块：NLLB-200 离线 + DeepSeek 专业精翻/审校 + 智能分流路由。"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import ctranslate2
import httpx
from tokenizers import Tokenizer

from .config import valid_service_url
from .glossary import GlossaryEntry
from .model_manager import NLLB_LOCAL_DIR, ensure_nllb_model

_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*")
_CLAUSE_MARK_RE = re.compile(
    r"\b(?:which|that|whereas|although|though|notwithstanding|provided|whereby|wherein|"
    r"because|unless|nevertheless|furthermore|consequently|however|therefore|moreover)\b",
    re.IGNORECASE,
)

_SPECIAL_NLLB_TAGS = {
    "<s>",
    "</s>",
    "<unk>",
    "<pad>",
    "eng_Latn",
    "zho_Hans",
    "zho_Hant",
    "jpn_Jpan",
    "kor_Hang",
    "rus_Cyrl",
    "fra_Latn",
    "deu_Latn",
    "spa_Latn",
}

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？])\s+")

PROFILE_LABELS: Dict[str, str] = {
    "general_pro": "通用专业翻译",
    "academic": "学术论文 / 科研",
    "legal": "法律 / 合同严谨",
    "business": "商务 / 公文",
    "literary": "文学 / 地道润色",
    "casual_offline": "日常免折腾（仅离线）",
}

PROFILE_INSTRUCTIONS: Dict[str, str] = {
    "general_pro": "译文准确、流畅、符合目标语专业表达习惯，保留代码标识符、数字与专有名词原貌。",
    "academic": "采用学术期刊与科研论文的客观严谨书面语体，逻辑衔接紧密，术语精准规范。",
    "legal": "采用法律文书与商业合同的严谨措辞，严守权利义务、限定条件与逻辑指代，不得随意省略或发挥。",
    "business": "采用清晰得体、简练专业的现代商务与公文表达风格。",
    "literary": "注重语境节奏、修辞韵味与地道中文表达，摆脱翻译腔，做到信达雅兼备。",
    "casual_offline": "自然清晰地传达原意即可。",
}

PROVIDER_PRESETS: Dict[str, Tuple[str, str, str]] = {
    "deepseek": ("DeepSeek 官方", "https://api.deepseek.com", "deepseek-chat"),
    "siliconflow": ("硅基流动 (SiliconFlow)", "https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3"),
    "custom": ("自定义 OpenAI 兼容接口", "https://api.deepseek.com", "deepseek-chat"),
}


def detect_lang_pair(text: str) -> Tuple[str, str]:
    """根据字符分布自动判断源语言与目标语言 (NLLB-200 代码)。"""
    if not text:
        return "eng_Latn", "zho_Hans"
    if _KANA_RE.search(text):
        return "jpn_Jpan", "zho_Hans"
    if _HANGUL_RE.search(text):
        return "kor_Hang", "zho_Hans"
    if _CYRILLIC_RE.search(text):
        return "rus_Cyrl", "zho_Hans"

    non_ws = re.sub(r"\s+", "", text)
    if non_ws:
        han_cnt = len(_HAN_RE.findall(non_ws))
        if han_cnt / len(non_ws) > 0.55:
            return "zho_Hans", "eng_Latn"

    return "eng_Latn", "zho_Hans"


def classify_complexity(text: str) -> Tuple[bool, str]:
    """智能分级判断：短句/UI 标签走本地零花费，长难句/学术多从句段落推荐走精翻。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return False, "空文本"

    words = _LATIN_WORD_RE.findall(cleaned)
    word_count = len(words)
    clause_hits = len(_CLAUSE_MARK_RE.findall(cleaned))
    punct_clauses = cleaned.count(";") + cleaned.count(":") + cleaned.count("—")
    sentence_ends = len(re.findall(r"[.!?。！？]", cleaned))
    line_count = len([ln for ln in cleaned.splitlines() if ln.strip()])

    if word_count >= 15:
        return True, f"长句段 ({word_count} 词)"
    if word_count >= 9 and (clause_hits >= 1 or punct_clauses >= 1 or sentence_ends >= 2):
        return True, "复合从句"
    if line_count >= 3 and word_count >= 10:
        return True, "多行段落"

    non_ws_cjk = len(_HAN_RE.findall(cleaned)) + len(_KANA_RE.findall(cleaned))
    if non_ws_cjk >= 45:
        return True, f"长文本 ({non_ws_cjk} 字)"

    return False, "短句 / 界面词汇"


def _split_long_text(text: str, max_chars: int = 360) -> List[str]:
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []

    parts = _SENTENCE_SPLIT_RE.split(text)
    chunks: List[str] = []
    curr = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if len(curr) + len(part) + 1 <= max_chars:
            curr = f"{curr} {part}".strip() if curr else part
        else:
            if curr:
                chunks.append(curr)
            if len(part) <= max_chars:
                curr = part
            else:
                for i in range(0, len(part), max_chars):
                    chunks.append(part[i : i + max_chars])
                curr = ""
    if curr:
        chunks.append(curr)
    return chunks


class OfflineNllbTranslator:
    """纯离线 CTranslate2 NLLB-200 INT8 翻译引擎（零付费 API，默认 CPU 零显存）。"""

    def __init__(
        self,
        model_dir: Path = NLLB_LOCAL_DIR,
        device: str = "cpu",
    ) -> None:
        self.model_dir = Path(model_dir)
        self.device = device
        self._lock = threading.Lock()
        self._translator: Optional[ctranslate2.Translator] = None
        self._tokenizer: Optional[Tokenizer] = None
        self._special_tokens: set[str] = set(_SPECIAL_NLLB_TAGS)

    def _ensure_loaded(self) -> None:
        if self._translator is not None and self._tokenizer is not None:
            return
        with self._lock:
            if self._translator is not None and self._tokenizer is not None:
                return
            ensure_nllb_model(model_dir=self.model_dir)
            tok = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
            for added in tok.get_added_tokens_decoder().values():
                self._special_tokens.add(added.content)

            device_to_use = self.device
            if device_to_use == "cuda" and ctranslate2.get_cuda_device_count() < 1:
                device_to_use = "cpu"

            try:
                tr = ctranslate2.Translator(
                    str(self.model_dir),
                    device=device_to_use,
                    compute_type="int8",
                    inter_threads=2,
                    intra_threads=4,
                )
            except Exception:  # noqa: BLE001
                tr = ctranslate2.Translator(
                    str(self.model_dir),
                    device="cpu",
                    compute_type="int8",
                    inter_threads=2,
                    intra_threads=4,
                )
            self._tokenizer = tok
            self._translator = tr

    def _encode(self, text: str, src_lang: str) -> List[str]:
        assert self._tokenizer is not None
        enc = self._tokenizer.encode(text, add_special_tokens=False)
        return [src_lang] + list(enc.tokens) + ["</s>"]

    def _decode(self, tokens: List[str]) -> str:
        assert self._tokenizer is not None
        ids: List[int] = []
        for t in tokens:
            if t in self._special_tokens:
                continue
            tid = self._tokenizer.token_to_id(t)
            if tid is not None:
                ids.append(tid)
        if not ids:
            return ""
        decoded = self._tokenizer.decode(ids, skip_special_tokens=True)
        return decoded.strip()

    def translate_texts(
        self,
        texts: List[str],
        src_lang: Optional[str] = None,
        tgt_lang: Optional[str] = None,
    ) -> List[str]:
        if not texts:
            return []
        self._ensure_loaded()
        assert self._translator is not None

        non_empty_idx: List[int] = []
        batch_sources: List[List[str]] = []
        batch_prefixes: List[List[str]] = []

        for idx, raw in enumerate(texts):
            cleaned = (raw or "").strip()
            if not cleaned:
                continue
            s_lang, t_lang = (
                (src_lang, tgt_lang)
                if (src_lang and tgt_lang)
                else detect_lang_pair(cleaned)
            )
            non_empty_idx.append(idx)
            batch_sources.append(self._encode(cleaned, s_lang))
            batch_prefixes.append([t_lang])

        outputs = [""] * len(texts)
        if not batch_sources:
            return outputs

        results = self._translator.translate_batch(
            batch_sources,
            target_prefix=batch_prefixes,
            beam_size=2,
            max_decoding_length=512,
            repetition_penalty=1.15,
        )
        for out_idx, res in zip(non_empty_idx, results):
            hyp = res.hypotheses[0] if res.hypotheses else []
            outputs[out_idx] = self._decode(hyp)
        return outputs

    def translate_paragraphs(self, paragraphs: List[str]) -> List[str]:
        if not paragraphs:
            return []
        chunks_per_para: List[Tuple[int, int]] = []
        flat_chunks: List[str] = []

        full_sample = "\n".join(paragraphs)
        src_lang, tgt_lang = detect_lang_pair(full_sample)

        for para in paragraphs:
            parts = _split_long_text(para)
            start = len(flat_chunks)
            flat_chunks.extend(parts)
            chunks_per_para.append((start, len(flat_chunks)))

        if not flat_chunks:
            return [""] * len(paragraphs)

        translated_chunks = self.translate_texts(
            flat_chunks, src_lang=src_lang, tgt_lang=tgt_lang
        )
        joiner = " " if tgt_lang == "eng_Latn" else ""
        out: List[str] = []
        for s, e in chunks_per_para:
            out.append(joiner.join(c for c in translated_chunks[s:e] if c).strip())
        return out


def _chat_endpoint(base_url: str) -> str:
    if not valid_service_url(base_url):
        raise ValueError("请使用 HTTPS 或本机回环地址，地址中不能包含凭据或查询参数")
    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/v1"):
        endpoint += "/v1"
    return endpoint + "/chat/completions"


class DeepSeekTranslator:
    """OpenAI 兼容流式精翻引擎（主适配 DeepSeek，支持文体、术语表对齐与审校模式）。"""

    def __init__(self, timeout: float = 35.0) -> None:
        self._timeout = timeout

    @staticmethod
    def build_prompts(
        text: str,
        user_profile: str = "general_pro",
        review_mode: bool = False,
        glossary_hits: Optional[List[GlossaryEntry]] = None,
    ) -> Tuple[str, str]:
        src_lang, tgt_lang = detect_lang_pair(text)
        direction = (
            "将中文精准翻译为地道英文"
            if tgt_lang == "eng_Latn"
            else "将外文精准翻译为地道简体中文"
        )
        style_hint = PROFILE_INSTRUCTIONS.get(
            user_profile, PROFILE_INSTRUCTIONS["general_pro"]
        )

        sys_parts = [
            f"你是一位资深翻译硕士级别的{direction}专家。{style_hint}",
            "只输出译文结果本身，不要输出开场白或多余寒暄。",
        ]
        if glossary_hits:
            terms_lines = "\n".join(f"- {g.source} => {g.target}" for g in glossary_hits)
            sys_parts.append(f"【强制术语对照表】以下术语必须严格按指定译法翻译：\n{terms_lines}")

        if review_mode:
            sys_parts.append(
                "请按以下三段结构输出，方便译后审校：\n"
                "【意译润色】\n（流畅地道、符合对应文体的最终译文）\n\n"
                "【直译参照】\n（紧贴原文语序与词义的直译版本）\n\n"
                "【译点拆解】\n（用 1~2 句简明指出长难句结构处理或关键术语选词理由）"
            )

        return "\n\n".join(sys_parts), text.strip()

    @staticmethod
    def estimate_cny(prompt_tokens: int, completion_tokens: int) -> float:
        # 参考 DeepSeek-V3 定价估算（约 ¥2/百万输入，¥8/百万输出）
        return (prompt_tokens * 2.0 + completion_tokens * 8.0) / 1_000_000.0

    def translate_stream(
        self,
        text: str,
        api_key: str,
        base_url: str = "https://api.deepseek.com",
        model: str = "deepseek-chat",
        user_profile: str = "general_pro",
        review_mode: bool = False,
        glossary_hits: Optional[List[GlossaryEntry]] = None,
        on_delta: Optional[Callable[[str], None]] = None,
    ) -> Tuple[str, int, int]:
        key = (api_key or "").strip()
        if not key:
            raise RuntimeError("尚未填写 DeepSeek API Key")

        url = _chat_endpoint(base_url)

        sys_prompt, user_prompt = self.build_prompts(
            text=text,
            user_profile=user_profile,
            review_mode=review_mode,
            glossary_hits=glossary_hits,
        )
        payload = {
            "model": model.strip() or "deepseek-chat",
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }

        acc: List[str] = []
        prompt_tok = 0
        comp_tok = 0
        with httpx.Client(
            timeout=httpx.Timeout(10.0, read=self._timeout), follow_redirects=False
        ) as client:
            with client.stream("POST", url, headers=headers, json=payload) as resp:
                if not resp.is_success:
                    raise RuntimeError(f"精翻请求失败 (HTTP {resp.status_code})")

                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except ValueError:
                        continue
                    usage = chunk.get("usage")
                    if isinstance(usage, dict):
                        prompt_tok = int(usage.get("prompt_tokens") or prompt_tok)
                        comp_tok = int(usage.get("completion_tokens") or comp_tok)
                    choices = chunk.get("choices") or []
                    if choices:
                        delta = (choices[0].get("delta") or {}).get("content")
                        if delta:
                            acc.append(delta)
                            if on_delta is not None:
                                on_delta("".join(acc))

        result = "".join(acc).strip()
        if not result:
            raise RuntimeError("精翻服务未返回译文")
        if not prompt_tok:
            prompt_tok = max(1, len(sys_prompt + user_prompt) // 3)
        if not comp_tok:
            comp_tok = max(1, len(result) // 2)
        return result, prompt_tok, comp_tok

    def test_connection(
        self,
        api_key: str,
        base_url: str = "https://api.deepseek.com",
        model: str = "deepseek-chat",
    ) -> Tuple[bool, str]:
        key = (api_key or "").strip()
        if not key:
            return False, "请先填写 API Key"
        try:
            url = _chat_endpoint(base_url)
            with httpx.Client(timeout=httpx.Timeout(10.0, read=15.0), follow_redirects=False) as client:
                resp = client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model.strip() or "deepseek-chat",
                        "messages": [{"role": "user", "content": "hi"}],
                        "max_tokens": 4,
                    },
                )
            if resp.status_code == 200:
                return True, "连接成功，Key 有效！"
            return False, f"接口返回 HTTP {resp.status_code}"
        except Exception:  # 不回显远端响应、请求头或底层网络异常
            return False, "连接失败，请检查服务地址、网络和接口配置"
