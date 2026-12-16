# SnapTrans

Windows 桌面截图翻译工具。按 **Alt + Q** 框选屏幕文字，查看译文卡片或原位贴图。按 **Alt + W** 可重用上一次的截图区域。控制中心也支持直接输入文本、查词和导入术语表。

![SnapTrans 控制中心与本地翻译示例](assets/snaptrans.png)

*界面使用合成句子和本机模型渲染。图中耗时只代表该次操作。*

## 快速开始

准备 Windows 10/11 x64 和 64 位 Python，建议使用 3.12。在项目根目录的 Git Bash 中执行以下命令。

```sh
python -m venv .venv
. .venv/Scripts/activate
python -m pip install -r requirements.txt
python main.py --self-test
python main.py
```

自检只验证依赖导入和 Qt 初始化，成功后直接退出。正常启动时，如果缺少资源，应用会询问是否下载数百 MB 的翻译模型和英汉词典。选择离线使用即可跳过在线配置。首次准备完成后，在控制中心输入 `asynchronous` 试试查词。

**资源限制**　[默认 NLLB 模型](https://huggingface.co/facebook/nllb-200-distilled-600M)采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，仅限非商业用途。请先阅读[第三方说明](THIRD_PARTY_NOTICES.md)。

## 一次翻译经过哪些步骤

1. 用系统热键或托盘启动框选，RapidOCR 在本机识别文字并合并段落。
2. 英文单词可查询 ECDICT 和自备的 MDX 词典。段落默认使用 CTranslate2 运行 NLLB，按语种选择翻译方向。
3. 可选的在线精翻支持 DeepSeek、硅基流动或兼容 Chat Completions 的自定义服务。只有配置服务后手动选择、设为默认引擎或启用智能分流，才会向该服务发送待译文本和相关术语。开启分流后，长难句可自动走在线服务。
4. 卡片展示译文，原位贴图按识别框用本地模型排版。文本翻译记录保存在本机，最多保留 25 条。

## 配置和数据

| 位置 | 内容 |
| --- | --- |
| `settings.json` | 在线精翻的本地密钥，明文保存，请限制文件权限。只在应用设置页填写 |
| `config.json` | 偏好、快捷键、服务地址、模型名与用量估算 |
| `history.json`、`glossary.json` | 历史原文、译文和个人术语 |
| `models/`、`dicts/`、`logs/` | 模型、词库、用户词典和诊断日志 |

以上本地数据已配置为默认忽略。旧配置启动时会验证凭据迁移，发现两个文件的值冲突时会保留原文件。不要把访问凭据放进服务地址、脚本、截图或问题报告。服务地址应使用 HTTPS，本机回环服务可用 HTTP。在线服务可能计费，应用中的费用仅为估算。

如果需要处理敏感文本，选择纯离线引擎，关闭智能分流和自动复制，并按需清空翻译历史。日语、韩语增强识别首次启用时还需下载对应资源。

## 常见问题

- **模型下载失败**　可以在可信环境准备完整的 [CT2 模型目录](https://huggingface.co/JustFrederik/nllb-200-distilled-600M-ct2-int8)，放入 `models/nllb-200-600M-int8/`。词典支持放入 `models/dict/ecdict.csv` 后重新启动建库。普通启动不会安装模型转换工具。
- **快捷键冲突**　在控制中心的「日常与热键」页重新录制。关闭窗口后如仍在托盘中运行，可从托盘彻底退出。
- **本地词典**　参照 [MDX 放置说明](dicts/放入MDX词典说明.txt)，请自行取得使用权。

## 测试与本地构建

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q -rs
python build_exe.py
```

缺少 NLLB 或 ECDICT 时，依赖它们的集成测试会标为跳过。其余测试使用合成输入和模拟在线响应。GitHub Actions 在 Windows 上执行自检和测试。构建需使用没有旧版 `dist/SnapTrans` 的干净目录，输出不复制本机模型、配置或历史。

## 版权

© 2026 SnapTrans Contributors。保留所有权利，暂未授予开源许可。详见[版权声明](COPYRIGHT.md)和[安全反馈](SECURITY.md)。
