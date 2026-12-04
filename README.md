# LexiNote

一个轻量、零第三方依赖、可自托管的个人单词本 Web 应用，基于 **Python 标准库 + SQLite + 原生 HTML/CSS/JS** 构建，支持桌面端与手机端访问同一份服务端词库。

## 核心特性

- **即时查词与翻译**：支持输入英文单词、短语或中文，自动聚合有道词典建议、Free Dictionary API（音标/词性/例句）与 MyMemory 兜底翻译；外网波动时自动提示并支持手动录入。
- **跨设备语音朗读**：支持美音（US）/ 英音（UK）切换与 `0.8x / 1.0x / 1.2x` 语速调节；优先走服务端同源 `/api/tts` 音频代理，失败时自动降级到浏览器 `Web Speech API`。
- **SQLite 服务端持久化**：开启 WAL 模式与去重规范化（忽略大小写与多余空白），支持搜索、状态筛选（学习中 / 已掌握）、标签筛选、编辑笔记、JSON/CSV 导入导出。
- **双模式复习自测**：内置「看词识义（抽卡）」与「听音拼写（听写）」，记录复习与正确次数。
- **移动端适配与可选访问口令**：针对手机竖屏做了防缩放、触控优化与底部抽屉弹窗；支持在 `config.json` 配置 `access_token` 开启口令保护。

## 界面预览

| 桌面端主页 | 移动端主页 | 移动端复习自测 |
| --- | --- | --- |
| ![桌面端主页](docs/screenshots/desktop-main.png) | ![移动端主页](docs/screenshots/mobile-main.png) | ![移动端复习自测](docs/screenshots/mobile-review.png) |

## 快速开始

### 方式一：本地 Python 直接运行（需要 Python 3.10+，无需安装依赖）

```bash
git clone https://github.com/zixiliuyue/lexinote.git
cd lexinote
python3 app.py
```

启动后访问 `http://127.0.0.1:8765/`（数据默认保存在 `data/vocab.db`）。

### 方式二：Docker Compose 自托管

```bash
git clone https://github.com/zixiliuyue/lexinote.git
cd lexinote
docker compose up -d
```

服务默认监听 `8765` 端口，词库持久化在本地 `./data/vocab.db`。如需使用 `host` 网络模式，可按 `docker-compose.yml` 注释切换或直接运行：

```bash
docker build -t lexinote:latest .
docker run -d --name lexinote --network host --restart unless-stopped -v "$(pwd)/data:/app/data" lexinote:latest
```

## 配置说明（`config.json`）

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `host` | `"0.0.0.0"` | HTTP 监听地址 |
| `port` | `8765` | HTTP 监听端口 |
| `db_path` | `"data/vocab.db"` | SQLite 数据库文件路径 |
| `lookup_timeout_sec` | `5.0` | 在线查词与 TTS 外部请求超时时间（秒） |
| `access_token` | `""` | 访问口令；留空表示免登录，填写后访问页面与接口需先输入该口令 |

> **安全提示**：如果将服务部署在公网服务器，建议务必在 `config.json` 设置高强度 `access_token`，并配合反向代理（HTTPS）使用。

## 外部数据源说明

在线查词与音频代理默认请求以下免 Key 公开接口，仅用于个人学习用途；实际可用性受网络环境与第三方服务限制影响，离线或限流场景可随时手动录入释义或回退浏览器语音合成：

- `dict.youdao.com/suggest` & `dict.youdao.com/dictvoice`
- `api.dictionaryapi.dev`
- `api.mymemory.translated.net`

## 开发与测试

```bash
# 语法与静态检查
python3 -m py_compile app.py backend/config.py backend/db.py backend/lookup.py backend/server.py
node --check static/app.js

# 运行单元测试（无外部网络依赖）
python3 -m unittest discover -s tests -v
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
