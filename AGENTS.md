# awesome-testflight-link 项目规则

> 项目特定规则（命令、架构、不可逆操作等）后续补充到这里；跨项目经验走下方双向同步规则。

## Issue 处理流程（添加 / 更新 TestFlight 链接）

1. 用 `gh issue view <N> --json number,title,body` 或 `gh api repos/{owner}/{repo}/issues/<N>` 读取 issue（禁止裸 `gh issue view`，会撞 GraphQL 弃用字段报错）。
2. 先验证链接：`curl -s -o /dev/null -w "%{http_code}" -A "Mozilla/5.0" https://testflight.apple.com/join/<CODE>`，并抓 `<title>` 核对 app 名；新链 200 且名称与 issue 描述一致才动手。
3. 数据流：`data/links.json` 的 `_links`（以 join code 为 key）是唯一数据源，`scripts/utils.py` 的 `renew_readme()` 生成 README（含各分区计数行，自动更新）。
4. 添加：`cd scripts && python3 add_link.py <code> ios[,ipados,macos,tvos]`（平台按 issue 描述，名称自动抓取）。
5. 换链（link 失效更新）：先 `add_link.py <新code> <原tables>`，再 `del_link.py <旧code>`；确认 README 中该 app 所有分区行都已指向新链。
6. 一个 issue 一个 commit，message 惯例：添加用 `Add new TestFlight link: <AppName> (fixes #N)`，更新用 `Update TestFlight link: <AppName> (fixes #N)`；只 add `README.md data/links.json`。
7. commit 后止步，push 由人工确认后执行（`fixes #N` 推送后自动关 issue）。

## 经验库双向同步（`../_ai/`）

跨项目经验库在 `../_ai/`（索引自 `../_ai/llms.txt`）。一进一出，两个动作都是必选项：

- **开发前先学习**：接到任务先读 `../_ai/llms.txt`（本文件已有知识库索引时以其为准），按本次任务涉及的主题读对应文件再动手；`workflow/` 目录全项目适用，其余目录（`frontend/` `sveltekit/` `gpui/` `rust/` `data/` `toolchain/`）按本项目技术栈选读。
- **开发后必沉淀**：本次开发中获得的经验教训（框架 / 平台行为、踩坑根因、性能陷阱、工具链易错点），凡对其他项目有参考价值的，按 `../_ai/meta/lessons-format.md` 的 Why / How 格式回写 `../_ai/` 对应技术域文件；没有合适文件就在该域新建一篇，并同步更新 `../_ai/llms.txt` 与 `_ai/README.md` 索引。
  - 回写必须**去项目化**：不写具体文件路径、常量值、版本号，只留「规则 + Why + How」，文首标注来源项目与时间。
  - 纯项目特定的细节留在本项目 `docs/`，不进 `../_ai/`。
