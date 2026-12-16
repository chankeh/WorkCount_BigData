# 教学工作量核算台

从青果教务平台按学期读取当前登录教师的数据，核算工作量，并按学校原模板生成带公式的预算、决算和个人学时表。

## 启动

安装 Python 3.11、Chrome/Chromium，并运行：

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

浏览器访问 `http://127.0.0.1:8765`。

## 双击运行包

macOS Apple Silicon 的压缩包在 `release/WorkCount-macOS-arm64.zip`，解压整个文件夹后双击“启动工作量系统.command”。Windows x64 的完整包生成后解压并双击“启动工作量系统.bat”。在 macOS Intel 上应使用 `WorkCount-macOS-x86_64.zip`，不要混用 CPU 架构。

每台电脑须事先安装 Google Chrome 或 Microsoft Edge，并能直接访问青果平台。Windows 会优先使用 Chrome，启动失败时自动回退到 Edge。Windows 包自带 159/158/156 版 ChromeDriver 和 EdgeDriver，连接器先试内置驱动，浏览器版本不匹配时才联网获取；若学校网络拦截驱动下载，可把驱动放到程序目录 `drivers/windows-x64`，或设置 `WORKCOUNT_CHROMEDRIVER` / `WORKCOUNT_EDGEDRIVER`。启动入口仅监听本机的 `127.0.0.1:8765`，关闭服务窗口即停止服务。详见包内的“离线使用说明.txt”。

本机重建 Apple Silicon 包：`bash tools/build_mac.sh`。Windows 和 Intel Mac 二进制由 `.github/workflows/build-portable.yml` 手动构建；工作流产物不含私有 Excel 模板，不是完整可用包。Windows 下载后运行 `python3 tools/assemble_ci_package.py 不含模板的ZIP Windows-x64`；Intel Mac 下载到 `release/ci-artifacts/macos-intel/` 后运行 `bash tools/assemble_mac_intel.sh`。完整包会在本机加入三个原模板，切勿公开发布。

## 使用

1. 每位教师使用自己的青果平台账号和密码登录。
2. 登录后只读取可用学期列表；点击“查询并计算”才读取所选学期。密码保存在服务器内存中的登录会话，退出或会话过期时清除，不写入数据库。
3. 每位教师只能使用自己的平台账号查询其本人数据；退出后可切换账号。
4. 选择学期后可查看核算明细，并生成原格式 Excel。
5. 个人学时表按周、日期和实际上课节次填写，例如 `1-2`、`3-4`、`5-7`，同时保留周合计、月合计和总表公式。
6. 理论任务、教学安排和个人学时事件来自平台；实践环节的指导教师人数和分组按学校原模板中的“实践教学安排表”校正（只统计纯数字工号的校内教师，HY/WP/Y 前缀的校外教师不计入指导教师分母），不接受用户本地 Excel 导入作为数据来源。
7. 教师所在院部默认取青果报表的“部门”；教研室和岗位名称默认“大数据教研室 / 校内专任”，可按工号在 `data/teacher_profiles.json` 配置，或用 `WORKCOUNT_TEACHER_DEPARTMENT`、`WORKCOUNT_TEACHER_POST` 设置默认值。格式：

   ```json
   {"2020878": {"department": "大数据教研室", "post": "校内专任"}}
   ```

8. 校历（开学日、春季假期）在 `tools/term_calendar.py`。尚未配置的学期会明确报错，不会根据“3月第一个周一”之类的规则猜测日期；使用新学期前请先补充该文件。

实时查询的数据只保存在当前服务器进程内存中；`data/workcount.db` 用于旧版演示和本地开发，不保存实时同步结果。服务器重启后须重新登录。导出的文件直接返回浏览器。

## 登录/读取学期失败排查

- 登录界面的红字如果是中文具体提示，按提示检查网络或稍后重试；如果是 `Message:` 这类裸英文，说明青果页面等待超时。
- 登录时只读取身份和学期列表，使用教师任务页面的学期下拉框；实际读取教学安排、理论任务、实践环节时还会再访问相应报表页面。
- macOS 启动窗口会把服务端日志追加写入 `data/server.log`；Windows 批处理现在也追加到 `data\server.log`。报障时请附最后几行错误。
- Windows 若报 Chrome/Edge 驱动失败，把 `启动工作量系统.bat` 窗口或 `data\server.log` 里“Chrome（内置驱动 159）”等几行一起发出；程序会依次尝试内置 159、内置 156 和联网驱动。
- 青果账号本身能否登录，请先用 Chrome 直接打开 `https://qgjw.suet.edu.cn` 验证；程序不保存密码。

## 部署到公网

GitHub 仓库只存代码。三个学校 Excel 原模板以及教师数据、账号密码都不能提交到公开仓库；将模板文件放在服务器的 `templates/` 目录，文件名须与 `app.py` 中的 `REQUIRED_TEMPLATES` 完全一致。`/ready` 会检查模板是否齐全。

服务器需安装 Docker Compose，具备访问 `qgjw.suet.edu.cn` 的网络，并为域名配置指向该服务器的 DNS A/AAAA 记录，开放 80/443 端口。运行：

```bash
WORKCOUNT_DOMAIN=workcount.example.org docker compose -f compose.yaml -f compose.production.yaml up -d --build
```

将命令中的域名替换为实际域名。Caddy 自动申请 HTTPS 证书，服务端 Cookie 标记为 `Secure`。不要直接把容器的 8765 HTTP 端口暴露到公网。可通过 `docker compose ps` 和 `https://你的域名/ready` 检查状态。

注意：本应用使用单进程内存会话和 SQLite，不应水平扩容或把登录任务分发到多个实例；公网长期运行还需要网络层访问控制、监控和适当的资源配额。部署前应核实青果平台允许的自动访问方式，并经学校确认教师数据的对外部署要求。

## 验证

```bash
PYTHONPYCACHEPREFIX=/tmp/workcount-pycache python3 -m py_compile app.py tools/platform_sync.py
python3 -m unittest discover -s tests -v
curl http://127.0.0.1:8765/health
```

环境变量：`WORKCOUNT_HOST`、`WORKCOUNT_PORT`、`WORKCOUNT_DB`、`WORKCOUNT_CONNECTOR_PYTHON`、`WORKCOUNT_CHROME_BINARY`、`WORKCOUNT_SECURE_COOKIES`、`WORKCOUNT_MAX_LOGINS`、`WORKCOUNT_TEACHER_DEPARTMENT`、`WORKCOUNT_TEACHER_POST`。
