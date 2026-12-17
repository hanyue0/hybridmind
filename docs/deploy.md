# 公网部署指南

> 目标：交付物要求的「可公网访问的在线演示地址」。
> 现状：**国赛版已覆盖部署到 ModelScope 创空间**（Docker SDK，免费 CPU 2 vCPU / 8 GB）；2026-12-16 覆盖，原 URL 不变。
> 空间：https://modelscope.cn/studios/hanyue0/hybridmind

## 零、实际部署记录（踩过的坑，按发生顺序）

| # | 现象 | 原因 | 解法 |
| --- | --- | --- | --- |
| 1 | `git push` 报成功，但空间仍显示「未部署任何内容」 | 创空间页面显示用的是 `master` 分支，曾推到 `main` | 2026-12-16 改为 `git push modelscope HEAD:master` 后成功；以 Space 页面当前分支为准 |
| 2 | 构建失败：`ResolutionImpossible` | `gradio 6.30` 要求 `starlette>=1.0.1`，而 `fastapi 0.115` 要求 `starlette<0.42` | 从依赖里删掉 gradio（Docker 模式跑的是 FastAPI，用不到它） |
| 3 | 端口探测不通 | Docker 模式端口**固定 7860**，不可配置 | `start.sh` 与健康检查统一改 7860 |
| 4 | 本地构不了镜像 | 本机未装 WSL2，Docker 守护进程起不来 | 直接在平台侧构建，本机不需要 Docker |

依赖修正后，构建耗时 **8 分钟**（14:37 → 14:45），
`llama-cpp-python` 取到预编译轮子，未触发源码编译。

## 一、为什么不能直接用现在的形态

开发时的本地推理走 Ollama 守护进程（`127.0.0.1:11434`），多数免费托管平台：

- 只允许**一个**容器，不保证能常驻第二个服务；
- 免费档内存 512 MB – 16 GB 不等，1.5B 模型需要约 1.2 GB；
- 构建机与运行机都不能假设有 GPU。

因此部署形态改为：**应用 + 本地模型同容器**，本地推理换成 llama.cpp 的
OpenAI 兼容服务（`llama_cpp.server`），应用侧复用云端那套 Provider，
不需要为本地单写一套客户端。这条代码路径已在本机验证：

```
LOCAL_BACKEND=openai
LOCAL_BASE_URL=http://127.0.0.1:11434/v1     # 本机用 Ollama 的 /v1 冒充
LOCAL_SERVED_MODEL=qwen2.5:1.5b
```

实测四条请求全部正常走通（`1+1` 走本地 p=0.99、`87+8` 走本地 p=0.97 等），
说明「本地后端 = OpenAI 兼容服务」这条路是通的。

## 二、已完成

| 产物 | 说明 |
| --- | --- |
| `app/providers/openai_provider.py` 的 `stream()` | 流式输出，云端与本地共用一个客户端 |
| `app/providers/__init__.py` 的 `build_local_provider()` | 按 `LOCAL_BACKEND` 选择 ollama / openai / llamacpp |
| `deploy/Dockerfile` | 单容器：应用 + llama-cpp server + 1 GB 模型 |
| `deploy/start.sh` | 容器内两进程编排与就绪等待 |

## 三、卡点

**本机 Docker 守护进程未启动**，无法构建镜像验证。盲写一个没跑过的 Dockerfile
直接交付是不负责任的——首次构建大概率会在 wheel 或模型下载上出问题。

## 四、三条路径（按推荐度排序）

### 路径 A：ModelScope 创空间（推荐，国内可访问、免费、16 GB 内存）

1. 注册 modelscope.cn（手机号即可）。
2. 「创空间」→ 新建 → SDK 选 **Docker**，硬件选 **CPU 免费实例**。
3. 把本仓库推到创空间的 Git 远端（页面会给地址）。
4. 在仓库根放一份 `Dockerfile`（把 `deploy/Dockerfile` 改名复制过去）。
5. 等待构建，得到 `https://modelscope.cn/studios/<用户名>/<空间名>` 的公网地址。

> 优势：评委在国内能直接打开，不需要梯子。这是我首选推荐的方案。

### 路径 B：Hugging Face Spaces（国际通用，但国内访问慢）

1. 注册 huggingface.co。
2. New Space → SDK **Docker** → CPU basic（16 GB 免费）。
3. 推送代码与 `Dockerfile`。
4. 得到 `https://<用户名>-<空间名>.hf.space`。

> 风险：国内访问可能超时，不适合作为唯一演示地址。

### 路径 C：临时公网隧道（无账号，即时可用，但不稳定）

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

得到形如 `https://xxx.trycloudflare.com` 的地址，本机关机即失效。
只适合提交前给老师/同学看一眼，**不适合写进省赛提交物**。

## 五、部署后需要验证的四件事

1. `GET /api/health` 返回 `cloud_ready: true`（云端密钥已注入）。
2. 首页能打开，输入框可输入。
3. 问「计算 87 + 8 的值。」→ 右侧显示**本地推理 LOCAL**，费用 ¥0。
4. 问一道两步应用题 → 右侧显示**云端推理 CLOUD**，费用非零。

## 六、安全注意

- 云端密钥通过环境变量注入（`CLOUD_API_KEY`），**绝不写进镜像层**。
- 公网实例会被爬虫扫到，密钥泄露会导致账单损失；建议单独申请一个限额密钥专供演示。
- 若平台支持，给 `/api/chat` 加一层简单的速率限制。

## 七、D5 检索依赖（2026-12-14，部署前必读）

- `requirements.txt` 已加入 `fastembed`、`numpy`；默认 Dense 模型是
  `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`（384 维，约 0.22 GB）。
- 首次使用会下载模型到 `models/fastembed/`。国内网络可在构建/启动环境设置
  `HF_ENDPOINT=https://hf-mirror.com`，或把模型目录一起打进镜像。
- 评测/演示前预建向量缓存：`python scripts/build_embedding_cache.py`；
  缓存位于 `data/papers/.cache/embeddings/`（不进 git，可由仓库脚本重建）。
- Dense 不可用时应用会自动回退 BM25；`GET /api/health` 返回请求的
  `retrieval_mode` 与 `dense_model`，评测 summary 记录实际模式与回退次数。
- **D12（2026-12-16）已覆盖部署国赛版**：推送 `f016c44`（D11 快照）到 `master` 后经 Space「重新部署」生效；随后补 `scipy` 依赖的 commit `058a6ef` 并再次部署。线上 `/api/graph` 第一次构建因缺 scipy 返回 500，补齐后 19 节点 / 71 边、22 工具、20 篇语料均验证通过。

## 八、D12 覆盖部署与依赖修正（2026-12-16）

- 部署方式：`git push modelscope HEAD:master` → ModelScope「空间文件」提示文件有更新 →「重新部署」→「确认部署」。原有 Space 地址与密文变量不变。
- 第一次部署 `f016c44` 后，`/api/graph` 500：space 运行日志报 `ModuleNotFoundError: No module named 'scipy'`（`networkx.pagerank` 需要 scipy，本机 venv 有所以本地未暴露）。
- `requirements.txt` 增补 `scipy>=1.13,<2.0` 后以 `058a6ef` 再次部署；`/api/graph` 返回 200（19 节点 / 71 边），`/api/agent/health` 22 工具、`/api/papers` 20 篇、`/api/survey` 6 节。
- 详细验证记录：`D:\桌面\桌面文件\AMC-传智\国赛\部署验证记录.md`。
- **D13（2026-12-17）已上线**：staging 推送 `master@1eedcde` 并经平台重新部署后，22:46 公网验证 8 页面 200、22 工具、20 篇语料、19/71 图谱、6 节/10 条来源综述、15 条公式、关注列表 2 主题/scheduler 运行；`/paper` 含 `version-modal`，`renderVersionConflict` 存在，静态引用已从 v8 升到 v9。完整 JSON 见 `国赛/部署验证/deployment_verification_d13_online.json`。
