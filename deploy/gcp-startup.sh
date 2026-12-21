#!/bin/bash
# Paste into Google Cloud: instance → 修改 → 自动化 → 启动脚本.
# Change the password below (8+ chars: letters, digits, ._@#%+=!-), save, then 重置 the VM.
# Runs on every boot: installs the first time, then pulls updates.
export SP_WEB_PASSWORD='改成你的访问密码'
if [ ! -d /opt/sp-src/.git ]; then
  apt-get update -qq && apt-get install -y -qq git
  git clone https://github.com/Stevenzsc/sp-usage-web /opt/sp-src
fi
cd /opt/sp-src && git pull -q || true
bash deploy/install.sh --public
