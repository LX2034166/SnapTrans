"""离线模型与词典下载、校验与多源国内兜底初始化管理器。"""

from __future__ import annotations

import csv
import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable, Optional

# 禁用 hf_xet，避免国内网络下 Xet 协议握手挂起；强制走镜像直连 HTTP 流
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import httpx
from huggingface_hub import hf_hub_download, snapshot_download

from .config import MODELS_DIR

ProgressCallback = Optional[Callable[[str, int], None]]

NLLB_REPO_ID = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
NLLB_LOCAL_DIR = MODELS_DIR / "nllb-200-600M-int8"

MODELSCOPE_NLLB_BASE = (
    "https://www.modelscope.cn/models/facebook/nllb-200-distilled-600M/resolve/master"
)
MODELSCOPE_NLLB_FILES = (
    "config.json",
    "generation_config.json",
    "sentencepiece.bpe.model",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "pytorch_model.bin",
)

DICT_DIR = MODELS_DIR / "dict"
DICT_DB_PATH = DICT_DIR / "ecdict.db"
DICT_CSV_URLS = (
    "https://cdn.jsdelivr.net/gh/skywind3000/ECDICT@master/ecdict.csv",
    "https://fastly.jsdelivr.net/gh/skywind3000/ECDICT@master/ecdict.csv",
    "https://raw.githubusercontent.com/skywind3000/ECDICT/master/ecdict.csv",
)

OCR_MODELS_DIR = MODELS_DIR / "ocr"
OCR_REC_SPECS = {
    "ja": ("SWHL/RapidOCR", "PP-OCRv1/japan_rec_crnn.onnx", "japan_rec_crnn.onnx"),
    "ko": (
        "SWHL/RapidOCR",
        "PP-OCRv1/korean_mobile_v2.0_rec_infer.onnx",
        "korean_mobile_v2.0_rec_infer.onnx",
    ),
}

HF_ENDPOINTS = ("https://hf-mirror.com", "https://huggingface.co")


def _emit(cb: ProgressCallback, msg: str, pct: int) -> None:
    if cb is not None:
        cb(msg, pct)


def is_nllb_ready(model_dir: Path = NLLB_LOCAL_DIR) -> bool:
    return (
        (model_dir / "model.bin").is_file()
        and (model_dir / "model.bin").stat().st_size > 500_000_000
        and (model_dir / "tokenizer.json").is_file()
    )


def _download_with_resume(
    url: str,
    dest: Path,
    progress_cb: ProgressCallback = None,
    label: str = "正在下载模型权重",
    connect_timeout: float = 10.0,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    downloaded = tmp.stat().st_size if tmp.is_file() else 0
    headers = {"Range": f"bytes={downloaded}-"} if downloaded > 0 else {}

    with httpx.Client(
        follow_redirects=True, timeout=httpx.Timeout(connect_timeout, read=60.0)
    ) as client:
        with client.stream("GET", url, headers=headers) as resp:
            if resp.status_code == 416:
                os.replace(tmp, dest)
                return
            resp.raise_for_status()

            is_partial = resp.status_code == 206
            if not is_partial:
                downloaded = 0

            content_len = int(resp.headers.get("content-length") or 0)
            total_size = (downloaded + content_len) if is_partial and content_len else content_len
            mode = "ab" if is_partial else "wb"

            last_pct = -1
            with tmp.open(mode) as out:
                for chunk in resp.iter_bytes(chunk_size=262144):
                    out.write(chunk)
                    downloaded += len(chunk)
                    if total_size > 0:
                        pct = min(99, int(downloaded * 100 / total_size))
                        if pct != last_pct and (pct % 5 == 0 or pct == 99):
                            last_pct = pct
                            mb_done = downloaded / (1024 * 1024)
                            mb_tot = total_size / (1024 * 1024)
                            _emit(progress_cb, f"{label} ({mb_done:.1f}/{mb_tot:.1f} MB)...", pct)

    os.replace(tmp, dest)


def _download_and_convert_from_modelscope(
    model_dir: Path,
    progress_cb: ProgressCallback = None,
) -> None:
    """仅供源代码模式显式启用，依赖由用户预先安装。"""
    from ctranslate2.converters import TransformersConverter

    with TemporaryDirectory(dir=model_dir.parent, prefix="nllb-") as folder:
        ms_tmp = Path(folder)
        for fname in MODELSCOPE_NLLB_FILES:
            target = ms_tmp / fname
            _download_with_resume(
                f"{MODELSCOPE_NLLB_BASE}/{fname}",
                target,
                progress_cb=progress_cb,
                label=f"正在从国内魔搭源拉取 {fname}",
                connect_timeout=15.0,
            )
        _emit(progress_cb, "正在本地量化模型...", 92)
        converter = TransformersConverter(
            str(ms_tmp),
            copy_files=["tokenizer.json", "sentencepiece.bpe.model",
                        "special_tokens_map.json", "tokenizer_config.json"],
            low_cpu_mem_usage=True,
        )
        converter.convert(str(model_dir), quantization="int8", force=True)


def ensure_nllb_model(
    progress_cb: ProgressCallback = None,
    model_dir: Path = NLLB_LOCAL_DIR,
    *,
    allow_conversion: bool = False,
) -> Path:
    if is_nllb_ready(model_dir):
        _emit(progress_cb, "离线翻译模型已就绪", 100)
        return model_dir

    model_dir.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None
    for idx, endpoint in enumerate(HF_ENDPOINTS):
        try:
            tag = "国内镜像" if idx == 0 else "官方源"
            _emit(progress_cb, f"正在拉取词表与配置 ({tag})...", 5)
            snapshot_download(
                repo_id=NLLB_REPO_ID,
                token=False,
                local_dir=str(model_dir),
                endpoint=endpoint,
                allow_patterns=["*.json", "*.txt", "*.model"],
                etag_timeout=8,
                max_workers=4,
            )

            model_bin = model_dir / "model.bin"
            if not model_bin.is_file() or model_bin.stat().st_size < 500_000_000:
                bin_url = f"{endpoint}/{NLLB_REPO_ID}/resolve/main/model.bin"
                _download_with_resume(
                    bin_url,
                    model_bin,
                    progress_cb=progress_cb,
                    label=f"正在下载离线翻译模型 ({tag})",
                    connect_timeout=10.0,
                )

            if is_nllb_ready(model_dir):
                _emit(progress_cb, "离线翻译模型下载完成", 100)
                return model_dir
        except Exception as exc:  # noqa: BLE001
            last_err = exc

    if allow_conversion:
        _download_and_convert_from_modelscope(model_dir, progress_cb=progress_cb)
        if is_nllb_ready(model_dir):
            _emit(progress_cb, "离线翻译模型准备完成", 100)
            return model_dir
    raise RuntimeError("离线翻译模型下载失败，请检查网络或手动准备模型目录") from last_err


def is_dictionary_ready(db_path: Path = DICT_DB_PATH) -> bool:
    if not db_path.is_file() or db_path.stat().st_size < 100_000:
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute("SELECT COUNT(*) FROM words").fetchone()
        conn.close()
        return bool(row and row[0] > 1000)
    except sqlite3.Error:
        return False


def _build_sqlite_from_csv(csv_path: Path, db_path: Path, progress_cb: ProgressCallback) -> None:
    tmp_db = db_path.with_suffix(".db.tmp")
    if tmp_db.exists():
        tmp_db.unlink()

    _emit(progress_cb, "正在构建本地 SQLite 词典索引...", 75)
    conn = sqlite3.connect(str(tmp_db))
    try:
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute(
            """
            CREATE TABLE words (
                word TEXT PRIMARY KEY COLLATE NOCASE,
                phonetic TEXT,
                translation TEXT,
                pos TEXT,
                tag TEXT,
                exchange TEXT
            )
            """
        )
        batch = []
        with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                w = (row.get("word") or "").strip()
                if not w:
                    continue
                batch.append(
                    (
                        w,
                        (row.get("phonetic") or "").strip(),
                        (row.get("translation") or "").strip(),
                        (row.get("pos") or "").strip(),
                        (row.get("tag") or "").strip(),
                        (row.get("exchange") or "").strip(),
                    )
                )
                if len(batch) >= 10000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO words (word, phonetic, translation, pos, tag, exchange) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        batch,
                    )
                    batch.clear()
            if batch:
                conn.executemany(
                    "INSERT OR IGNORE INTO words (word, phonetic, translation, pos, tag, exchange) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    batch,
                )
        conn.commit()
    finally:
        conn.close()

    os.replace(tmp_db, db_path)


def ensure_dictionary_db(
    progress_cb: ProgressCallback = None,
    db_path: Path = DICT_DB_PATH,
) -> Path:
    if is_dictionary_ready(db_path):
        _emit(progress_cb, "本地离线词典已就绪", 100)
        return db_path

    db_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path = db_path.parent / "ecdict.csv"
    tmp_csv = db_path.parent / "ecdict.csv.tmp"

    if not csv_path.is_file() or csv_path.stat().st_size < 1_000_000:
        last_err: Optional[Exception] = None
        for url in DICT_CSV_URLS:
            try:
                _emit(progress_cb, "正在下载离线英汉词典 (约 22MB)...", 20)
                with httpx.Client(
                    follow_redirects=True, timeout=httpx.Timeout(12.0, read=60.0)
                ) as client:
                    with client.stream("GET", url) as resp:
                        resp.raise_for_status()
                        with tmp_csv.open("wb") as out:
                            for chunk in resp.iter_bytes(chunk_size=131072):
                                out.write(chunk)
                os.replace(tmp_csv, csv_path)
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
        if not csv_path.is_file():
            raise RuntimeError("离线词典下载失败，请检查网络或手动准备词典") from last_err

    _build_sqlite_from_csv(csv_path, db_path, progress_cb)
    _emit(progress_cb, "离线词典初始化完成", 100)
    return db_path


def ensure_ocr_lang_model(
    lang: str,
    progress_cb: ProgressCallback = None,
    ocr_dir: Path = OCR_MODELS_DIR,
) -> Optional[Path]:
    if lang not in OCR_REC_SPECS:
        return None
    repo_id, remote_file, local_name = OCR_REC_SPECS[lang]
    target = ocr_dir / local_name
    if target.is_file() and target.stat().st_size > 1_000_000:
        return target

    ocr_dir.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None
    for endpoint in HF_ENDPOINTS:
        try:
            _emit(progress_cb, f"正在下载 {lang.upper()} 离线 OCR 模型...", 30)
            downloaded = hf_hub_download(
                repo_id=repo_id,
                token=False,
                filename=remote_file,
                local_dir=str(ocr_dir),
                endpoint=endpoint,
                etag_timeout=8,
            )
            downloaded_path = Path(downloaded)
            if downloaded_path.resolve() != target.resolve() and downloaded_path.is_file():
                os.replace(downloaded_path, target)
            if target.is_file():
                _emit(progress_cb, f"{lang.upper()} OCR 模型已就绪", 100)
                return target
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    raise RuntimeError(f"下载 {lang} OCR 模型失败，请检查网络") from last_err
