# SP 用电量网页版（sp-usage-web）

在自己电脑上看 SP Services（新加坡 SP Group）的半小时用电明细，不需要 Home Assistant。
登录流程和取数接口来自 [ha-sp-services](https://github.com/s0ftice/ha-sp-services)，账户和 CSV 导出接口参考了 [sp_api](https://github.com/kianhean/sp_api)，两者都是 MIT 许可。

> 非官方工具，用的是 SP 没公开的接口，SP 一改可能就失效。读数一般晚 6 到 8 小时。

## 功能

- 邮箱 + 密码登录，支持 SP 的短信验证码（OTP）；账户号可不填，自动用账户里的第一个电表
- 按天拉取 48 个半小时读数，存在本机，之后只补没拉全的天
- 每日柱状图（7/14/30/90 天/全部），点一天看半小时明细
- 总用电、日均、最高的一天、最新读数时间
- “导入 SP 完整历史”：用 SP 自带的 CSV 导出补更早的日数据和每月数据
- 导出 CSV（日期、时间、kWh、来源），也能直接下载 SP 原始 CSV：`/api/sp-csv?kind=hour|day|month`

## Windows 运行

1. 装 Python 3.9 或更新版本（python.org，安装时勾选 “Add python.exe to PATH”）。不需要装别的库。
2. 下载这个仓库（Code → Download ZIP 后解压，或 `git clone`）。
3. 双击 `start.bat`，或在文件夹里打开终端运行 `py app.py`。
4. 浏览器会自动打开 http://127.0.0.1:8765 ，用 SP Utilities app 的邮箱和密码登录。

换端口：`py app.py --port 9000`。按 Ctrl+C 退出。

## 部署到云服务器（Debian / Ubuntu，比如 Google Cloud VM）

在服务器的 SSH 窗口里：

```bash
sudo apt-get install -y git
git clone https://github.com/Stevenzsc/sp-usage-web
cd sp-usage-web
sudo bash deploy/install.sh --public
```

- 只有手机、没法用终端：把 `deploy/gcp-startup.sh` 的内容贴到实例的“修改 → 自动化 → 启动脚本”，改好里面的访问密码，保存后“重置”实例。每次开机都会自动安装或更新。
- 脚本会让你设一个**网页访问密码**（不是 SP 密码），然后把服务装成开机自启的后台服务。
- `--public` 会装 Caddy，自动申请 HTTPS 证书，网址是 `https://<外网IP用横杠连接>.sslip.io`。Google Cloud 上要在实例设置里勾选“允许 HTTP 流量”和“允许 HTTPS 流量”。有自己的域名的话：`DOMAIN=你的域名 sudo -E bash deploy/install.sh --public`。
- 不想暴露到公网：不加 `--public`，装 [Tailscale](https://tailscale.com) 后运行 `sudo tailscale serve --bg 8765`，手机装 Tailscale app 后就能用 `https://<机器名>.<tailnet>.ts.net` 打开。
- 更新：`git pull && sudo bash deploy/install.sh --public`。看日志：`journalctl -u sp-usage-web -f`。
- 外网 IP 变了（实例停机再开），重新跑一次安装脚本就会换成新网址。
- 服务器在海外时，SP 会把登录当成可疑请求（`requires_verification`）。办法：在家里电脑上运行本工具并登录，点“导出登录凭证”，再到服务器网页的登录页展开“导入登录凭证”粘贴进去。之后服务器只用 refresh token 续期，不再需要密码登录。

## 隐私

- 默认只监听 127.0.0.1，别的电脑访问不到；还检查了 Host 头和自定义请求头，挡住其他网页偷偷调用。
- 设了环境变量 `SP_WEB_PASSWORD` 后，所有接口都要先输访问密码（错 5 次锁 1 分钟）；不设密码就不允许对外监听。
- 密码和验证码只在登录那一刻用，不写盘、不打日志。
- SP 的登录凭证（token）和用电数据存在 `data/` 文件夹，已在 `.gitignore` 里。别把这个文件夹发给别人；“退出登录”会删掉凭证。

## 测试

`py -m unittest discover -s tests`（用假的 SP 响应，不会连 SP）。
