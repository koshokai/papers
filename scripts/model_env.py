"""给工作流输出翻译模型的文件名和下载地址（写进 $GITHUB_ENV）。"""
import config

t = config.TRANSLATE
print(f"GGUF_FILE={t['gguf_file']}")
print(f"GGUF_URL=https://huggingface.co/{t['gguf_repo']}/resolve/main/{t['gguf_file']}")
print(f"LLM_PARALLEL={t['parallel']}")
print(f"LLM_CTX={t['parallel'] * 8192}")
