# 第三方依赖与资源

本源码仓库不包含第三方模型权重、ECDICT 数据库或用户词典。安装 Python 依赖、下载资源和启用在线服务分别受其上游条款约束。下表供核对来源，最终以取得的具体版本及随附声明为准。

| 资源 | 使用方式 | 来源与条款 |
| --- | --- | --- |
| NLLB-200 distilled 600M | 首次运行确认后下载 INT8 转换版，或自行放置 | [上游模型卡](https://huggingface.co/facebook/nllb-200-distilled-600M)和[转换版模型卡](https://huggingface.co/JustFrederik/nllb-200-distilled-600M-ct2-int8)标注 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，限非商业用途。请同时阅读模型卡的适用范围和局限。 |
| ECDICT | 下载 CSV 后在本机建立索引 | [skywind3000/ECDICT](https://github.com/skywind3000/ECDICT)，MIT |
| OCR | 常规识别使用 Python 包自带模型，日语和韩语增强按需下载 | [RapidOCR](https://github.com/RapidAI/RapidOCR)、[RapidOCR 模型仓库](https://huggingface.co/SWHL/RapidOCR)及对应权重的说明 |
| MDX | 用户自行取得并放入本地词典目录 | [mdict-utils](https://pypi.org/project/mdict-utils/)，词典内容的权利独立于解析程序 |
| Qt for Python | 桌面界面 | [Qt for Python 许可说明](https://doc.qt.io/qtforpython-6/licenses.html) |
| 推理与文本处理 | 本地执行 | [CTranslate2](https://github.com/OpenNMT/CTranslate2)、[ONNX Runtime](https://github.com/microsoft/onnxruntime)、[Tokenizers](https://github.com/huggingface/tokenizers) |
| 图像、平台和网络 | 本地执行或下载资源 | [Pillow](https://github.com/python-pillow/Pillow)、[NumPy](https://github.com/numpy/numpy)、[pywin32](https://github.com/mhammond/pywin32)、[HTTPX](https://github.com/encode/httpx)、[Hugging Face Hub](https://github.com/huggingface/huggingface_hub) |

模型下载会访问 Hugging Face 或 hf-mirror，词典下载会访问 jsDelivr 或 GitHub。显式调用可选的模型转换功能时会访问 ModelScope。首次下载与后续使用离线翻译是两个独立步骤。

在线精翻由使用者选择服务商和模型，需遵守所选服务的条款、计费和数据政策。该项目与这些第三方没有官方隶属关系。

构建脚本仅用于本地验证。公开分发可执行程序前，需要按实际打包清单另行核对全部依赖、权重、再分发条件和随附许可文件。
