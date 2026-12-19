# AegisOps

AegisOps 是一个在本地运行的运维工作台。你可以让它检查 Redis 状态，也可以从自己的知识库或 Wiki.js 查资料，生成带原文引用的研究报告。

- **运维诊断**：检查 Redis 连通性、内存和服务信息，结合知识库定位问题。
- **知识库问答**：上传 TXT，处理后检索文档并查看回答来源。
- **研究报告**：管理员可用 Research 查询已同步的 Wiki 页面，查看和恢复研究任务。

## 在 Windows 上运行

需要 Python 3.13、Docker Desktop（含 Compose）、一个可访问的 Wiki.js 实例，以及可用的模型 API。

1. 在仓库根目录执行 `Copy-Item backend/.env.example backend/.env`。如果已有配置，直接编辑已有文件。填写 MySQL 密码、Wiki 读取令牌、模型 API Key 和模型名，具体变量见 [配置示例](backend/.env.example)。
2. 在 Wiki.js 发布一篇名为 `Redis Health Check` 的示例页，例如写入 `Redis responds to PING with PONG.`，并让读取令牌有权访问该页。没有 Wiki.js 时，先设置 `WIKI_POSTGRES_PASSWORD`，再运行下面的命令，访问 [Wiki.js](http://127.0.0.1:3000/) 完成初始化。

   ```powershell
   docker compose --env-file backend/.env -f backend/compose.wiki.yaml up -d
   ```

3. 从仓库根目录启动服务。脚本会启动容器、同步 Wiki 示例页并提示设置管理员密码。首次运行会下载检索模型，终端返回工作台地址后再打开页面。

   ```powershell
   py -3.13 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install python-dotenv
   .\.venv\Scripts\python.exe backend/dev_setup.py --admin aegisops-admin
   ```

默认使用 [运维工作台](http://127.0.0.1:8000/research/) 和 [API 文档](http://127.0.0.1:8000/docs)。如果 Wiki.js 使用其他端口或地址，可通过 `--wiki-url` 和 `--public-wiki-url` 分别指定容器可访问的地址和浏览器引用地址。

## 试一次

登录后打开 **Ops**，点击 Redis 连通性或内存检查，查看返回结果。再打开 **Research**，搜索 Wiki 示例页，打开报告里的引用核对原文。要试自己的资料，创建知识库并上传 TXT，处理完再提问。
