# 本地资料检索

在学习助手打开「资料检索」，点「更新索引」。索引读取材料索引里的当前版课件，以及你主动放入
本机 Planner 下「检索资料」文件夹的 PDF、UTF-8 TXT 和 Markdown。支持文字 PDF 的页码。
临时无法读取、加密、超出 64 MiB 或需要 OCR 的文件，会在刷新结果说明原因。
每次同步、移动或删除课件后，再更新索引。更新只重建变动的版本并清理已移除的条目。
用关键词模式更新时，内容未变化的资料会保留已有的语义索引。新资料或有改动的资料可在语义或混合模式下更新向量。

搜索结果列出原文片段、文件名、课程和 PDF 页码。关键词模式使用本机 SQLite FTS5。
练习结束后的「查找复习资料」会用对应课程和知识点打开检索。

## 可选本地语义模型

在项目自己的 Python 环境安装 pypdf 以索引 PDF。语义检索另需 numpy、onnxruntime 和 tokenizers。
Windows 下可在项目根目录运行以下命令。

```powershell
uv pip install --python .venv\Scripts\python.exe pypdf numpy onnxruntime tokenizers
```

在 macOS 上，从项目目录运行以下命令。

```bash
uv pip install --python .venv/bin/python pypdf numpy onnxruntime tokenizers
```

本地模型测试使用 [Xenova/multilingual-e5-small](https://huggingface.co/Xenova/multilingual-e5-small/tree/main)。
下载根目录的 tokenizer.json 和 onnx/model_quantized.onnx，将后者改名为 model.onnx，放在同一目录。
在启动学习助手前设置环境变量 TUM_RETRIEVAL_MODEL 指向这个目录。
以语义模式或混合模式更新索引，然后再查询。模型加载和推理在本机完成。
关键词模式可独立使用。模型或文件需要更新时，先重新建立索引。
若更换模型，选择语义或混合模式重新索引。

索引是 Planner 目录下的「资料检索.db」，包含课件正文片段，属于个人资料。
测试使用虚构文件，运行 `python -I -B tests/test_local_retrieval.py`。
配置真实本机模型后，测试也会输出一个虚构中英文查询的 Recall@5 和耗时，供安装后的功能验证。
