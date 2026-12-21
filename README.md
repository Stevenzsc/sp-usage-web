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

## 隐私

- 服务只监听 127.0.0.1，别的电脑访问不到；还检查了 Host 头和自定义请求头，挡住其他网页偷偷调用。
- 密码和验证码只在登录那一刻用，不写盘、不打日志。
- SP 的登录凭证（token）和用电数据存在 `data/` 文件夹，已在 `.gitignore` 里。别把这个文件夹发给别人；“退出登录”会删掉凭证。

## 测试

`py -m unittest discover -s tests`（用假的 SP 响应，不会连 SP）。
