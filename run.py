# -*- coding: utf-8 -*-
"""一键启动脚本：自动装依赖 → 找一个空闲端口 → 启动服务 → 打开浏览器。

用法（在项目目录下）：
    Windows：      py run.py
    macOS / Linux：python3 run.py

可选环境变量：
    HOST=0.0.0.0   让局域网内其他电脑也能访问（默认只用本机 127.0.0.1）
    PORT=5050      指定端口（默认 5050，被占用时自动往后找）
"""
import importlib.util
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
sys.path.insert(0, BASE)


def ensure_deps():
    need = [m for m in ('flask', 'docx') if importlib.util.find_spec(m) is None]
    if not need:
        return
    print('[1/3] 首次运行，正在安装依赖（flask、python-docx）...')
    req = os.path.join(BASE, 'requirements.txt')
    try:
        subprocess.check_call([sys.executable, '-m', 'pip', 'install', '-r', req])
    except subprocess.CalledProcessError:
        print('      默认源安装失败，改用清华镜像重试 ...')
        subprocess.check_call([sys.executable, '-m', 'pip', 'install', '-r', req,
                               '-i', 'https://pypi.tuna.tsinghua.edu.cn/simple'])
    print('      依赖安装完成')


def free_port(start):
    for p in range(start, start + 20):
        with socket.socket() as s:
            try:
                s.bind(('127.0.0.1', p))
                return p
            except OSError:
                continue
    return start


def main():
    ensure_deps()
    host = os.environ.get('HOST', '127.0.0.1')
    base_port = int(os.environ.get('PORT', '5050'))
    port = free_port(base_port)
    url = 'http://127.0.0.1:%d/' % port
    print('[2/3] 正在启动「党委组织员核查工作台」...')
    print('      浏览器将自动打开：%s' % url)
    print('      停止服务：运行 py stop.py（或双击“停止核查工作台.bat”）')
    if port != base_port:
        print('      （%d 端口被占用，已改用 %d）' % (base_port, port))
    # 记下本次使用的端口，供 stop.py 停止服务时定位
    try:
        os.makedirs(os.path.join(BASE, 'data'), exist_ok=True)
        with open(os.path.join(BASE, 'data', 'port.txt'), 'w', encoding='utf-8') as fp:
            fp.write(str(port))
    except OSError:
        pass

    def open_later():
        time.sleep(1.5)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=open_later, daemon=True).start()

    import app as webapp
    print('[3/3] 服务已就绪。')
    webapp.app.run(host=host, port=port, debug=False)


if __name__ == '__main__':
    main()