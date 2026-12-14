# AI 世界趋势观测 · 每日语音早报

一个**零服务器、架设完彻底不用开电脑、纯手机收听**的轻量级 AI 前沿语音工具。

每天北京时间 **06:17** 由 GitHub Actions 在云端自动启动（错开整点排队高峰），**07:00 前**发布到 Apple 播客与网页：
1. **全球一手源抓取**：Hacker News 高分 AI 讨论、Hugging Face Daily Papers、OpenAI / Google DeepMind / Google AI / Google Research / Hugging Face / NVIDIA 官方博客（官方源独立 72 小时窗口，周一也不漏周末重磅）、MIT Tech Review、TechCrunch、The Verge、VentureBeat、Simon Willison、Reddit（云端常被 403，自动跳过）、arXiv。
2. **去重 + 精排 Top 10 + 英文精译听觉稿**：跨天去重不播旧闻，调用大模型把英文前沿动态翻译并改写成**适合用耳朵听的中文单人新闻早报**（约 7–9 分钟）。
3. **免费自然中文配音**：微软 `edge-tts`（默认 `zh-CN-YunxiNeural`，可随时切换女声 `zh-CN-XiaoxiaoNeural`）。
4. **双端手机收听**：
   - **Apple 播客（推荐）**：自动更新标准 Podcast RSS（`feed.xml`），iPhone 每天早上自动同步，节目单里自带 10 条中文要点与英文原文链接。
   - **手机网页播放器**：自动发布高颜值移动端 H5 播放页（`index.html`），支持锁屏播放控制、0.8x–2.0x 倍速、快进快退与往期回听。

---

## 一、云端上线只需 3 步（之后再也不用开电脑）

### 第 1 步：创建 GitHub 仓库并推送代码
将本项目推到你的 GitHub 仓库（例如 `ai-daily-briefing`）。

### 第 2 步：配置大模型 API Key（至少一个）
> ⚠️ GitHub Models（`models.github.ai`）已退役，**不再提供“免 Key 开箱即用”**，必须配置下列至少一个 Provider。

到仓库 `Settings` → `Secrets and variables` → `Actions` 添加。配置多个时按 **Gemini → OpenAI 兼容 → Anthropic** 顺序自动回退（前一个全部失败才尝试下一个）：

- **Google Gemini（推荐，免费额度）**：在 [Google AI Studio](https://aistudio.google.com/apikey) 免费申请 Key，Secrets 填 `GEMINI_API_KEY`。
  - 默认模型链：`gemini-flash-latest` → `gemini-3.5-flash` → `gemini-3.5-flash-lite` → `gemini-3-flash-preview` → `gemini-flash-lite-latest`；
  - 如需固定模型，可在 Variables 中设置 `GEMINI_MODEL`（会优先尝试，失败后仍回退到上述链）。
- **DeepSeek / 通义千问 / OpenAI 等 OpenAI 兼容接口**：Secrets 填 `OPENAI_API_KEY`，Variables 填 `OPENAI_BASE_URL`、`OPENAI_MODEL`。
  - DeepSeek 示例：`OPENAI_BASE_URL=https://api.deepseek.com/v1`、`OPENAI_MODEL=deepseek-chat`；
  - 通义千问示例：`OPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1`、`OPENAI_MODEL=qwen-plus`。
- **Anthropic Claude**：Secrets 填 `ANTHROPIC_API_KEY`，可选 Variables `ANTHROPIC_MODEL`（默认 `claude-haiku-5-5`）。

容错机制：单模型遇到 `429` / `503` / 超时会按 2s、4s 退避重试 2 次再切换下一个模型；返回内容会校验 10 条口播的 `title_zh` / `one_liner` / `spoken_segment` 均非空。日志只打印 HTTP 状态码、Content-Type 和前 200 字符片段，**Key 通过 HTTP Header 传递并全程脱敏，不会出现在日志中**。

### 第 3 步：开启 GitHub Pages 并跑通第一期
1. 进入仓库 `Settings` → `Pages` → `Build and deployment` → `Source` 选择 **GitHub Actions**。
2. 进入 `Actions` → 选择 **Daily AI Briefing Podcast** → 点 **Run workflow** 手动触发第一期（可选填 `date`=`YYYY-MM-DD` 补跑/重跑指定日期，留空为北京时间今天）。
3. 约 1–2 分钟跑完后，你会得到两个专属手机地址（把 `<用户名>` 和 `<仓库名>` 换成你的）：
   - **Apple 播客订阅地址**：`https://<用户名>.github.io/<仓库名>/feed.xml`
   - **手机网页播放器地址**：`https://<用户名>.github.io/<仓库名>/`

---

## 二、iPhone 订阅方式（只需操作一次）

1. 打开 iPhone 自带的 **「播客」（Apple Podcasts）** App。
2. 点底部 **「资料库」** → 点右上角 **「…」** → 选择 **「通过 URL 关注节目…」**。
3. 粘贴你的 `feed.xml` 地址并点击关注。
4. 以后每天早上 7 点前，新的一期 AI 前沿 Top 10 语音早报就会自动出现在你的播客里，戴上耳机即可开听！

---

## 三、本地试跑命令（开发/调试用）

```powershell
pip install -r requirements.txt
copy .env.example .env
# 在 .env 中填好 GEMINI_API_KEY 或 OPENAI_API_KEY 后执行：
python -m src.run_daily
```

可选参数：
- 切换女声主播：`python -m src.run_daily --voice zh-CN-XiaoxiaoNeural`
- 仅重建网页和 RSS：`python -m src.run_daily --rebuild-site-only`
- 指定日期补跑：`python -m src.run_daily --date 2026-12-14`

运行单元测试（标准库 `unittest`，不访问网络）：

```powershell
python -m unittest discover -s tests -v
```

## 四、视频号每日竖屏短视频（独立流水线）

与播客完全解耦：`.github/workflows/daily_video.yml` 在「Daily AI Briefing Podcast」成功后自动接力，
读取 `data/episodes.json` 当期 Top 10，生成 1080×1920 竖屏成片（3 分 30 秒～4 分 30 秒）、3:4 / 9:16 封面与发布文案。

- 成片与封面上传到 GitHub Releases（tag `video-YYYY-MM-DD`），仓库只提交 `data/videos.json`、`site/video.html` 与约 50KB 的封面缩略图；
- 手机打开 `https://<owner>.github.io/<repo>/video.html` 即可下载 MP4、封面并一键复制视频号文案；
- 手动触发：Actions → Daily AI Video (WeChat Channels) → Run workflow（可选 date / voice / no_llm）。

```bash
python -m src.run_video --date 2026-12-14            # 输出到 dist/video（已 .gitignore）
python -m src.run_video --no-llm --covers-only       # 仅封面与文案，快速预览
```
