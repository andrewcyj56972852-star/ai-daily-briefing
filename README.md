# AI 世界趋势观测 · 每日语音早报

一个**零服务器、架设完彻底不用开电脑、纯手机收听**的轻量级 AI 前沿语音工具。

每天北京时间 **07:00** 由 GitHub Actions 在云端自动运行：
1. **全球一手源抓取**：Hacker News 高分 AI 讨论、Hugging Face Daily Papers、OpenAI / Google AI / Hugging Face / NVIDIA 官方博客、MIT Tech Review、TechCrunch、The Verge、VentureBeat、Simon Willison、Reddit、arXiv。
2. **去重 + 精排 Top 10 + 英文精译听觉稿**：跨天去重不播旧闻，调用大模型把英文前沿动态翻译并改写成**适合用耳朵听的中文单人新闻早报**（约 7–9 分钟）。
3. **免费自然中文配音**：微软 `edge-tts`（默认 `zh-CN-YunxiNeural`，可随时切换女声 `zh-CN-XiaoxiaoNeural`）。
4. **双端手机收听**：
   - **Apple 播客（推荐）**：自动更新标准 Podcast RSS（`feed.xml`），iPhone 每天早上自动同步，节目单里自带 10 条中文要点与英文原文链接。
   - **手机网页播放器**：自动发布高颜值移动端 H5 播放页（`index.html`），支持锁屏播放控制、0.8x–2.0x 倍速、快进快退与往期回听。

---

## 一、云端上线只需 3 步（之后再也不用开电脑）

### 第 1 步：创建 GitHub 仓库并推送代码
将本项目推到你的 GitHub 仓库（例如 `ai-daily-briefing`）。

### 第 2 步：免配置大模型（默认开箱即用！）
工作流已默认启用 **GitHub Models**（通过 GitHub Actions 内置 `GITHUB_TOKEN` 免费调用 `openai/gpt-4.1-mini` / `gpt-4o-mini`），**无需申请任何第三方 API Key 即可直接日更！**

如果你以后想换成其他模型，只需到仓库 `Settings` → `Secrets and variables` → `Actions` 添加任意一个（优先级高于内置免费模型）：
- **DeepSeek（国内极低价、中文口播极自然）**：Secrets 填 `OPENAI_API_KEY`，Variables 填 `OPENAI_BASE_URL=https://api.deepseek.com/v1`、`OPENAI_MODEL=deepseek-chat`。
- **Google Gemini**：Secrets 填 `GEMINI_API_KEY`。
- **Anthropic Claude**：Secrets 填 `ANTHROPIC_API_KEY`。

### 第 3 步：开启 GitHub Pages 并跑通第一期
1. 进入仓库 `Settings` → `Pages` → `Build and deployment` → `Source` 选择 **GitHub Actions**。
2. 进入 `Actions` → 选择 **Daily AI Briefing Podcast** → 点 **Run workflow** 手动触发第一期。
3. 约 1–2 分钟跑完后，你会得到两个专属手机地址（把 `<用户名>` 和 `<仓库名>` 换成你的）：
   - **Apple 播客订阅地址**：`https://<用户名>.github.io/<仓库名>/feed.xml`
   - **手机网页播放器地址**：`https://<用户名>.github.io/<仓库名>/`

---

## 二、iPhone 订阅方式（只需操作一次）

1. 打开 iPhone 自带的 **「播客」（Apple Podcasts）** App。
2. 点底部 **「资料库」** → 点右上角 **「…」** → 选择 **「通过 URL 关注节目…」**。
3. 粘贴你的 `feed.xml` 地址并点击关注。
4. 以后每天早上 7 点后，新的一期 AI 前沿 Top 10 语音早报就会自动出现在你的播客里，戴上耳机即可开听！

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
