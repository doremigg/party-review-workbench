# -*- coding: utf-8 -*-
"""停止后台运行的「党委组织员核查工作台」。

按 data/port.txt 记录的端口（默认 5050）找到正在监听的进程并结束。
用法：py stop.py
"""
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
PORT_FILE = os.path.join(BASE, 'data', 'port.txt')


def get_port():
    port = '5050'
    if os.path.exists(PORT_FILE):
        try:
            port = open(PORT_FILE, encoding='utf-8').read().strip() or port
        except OSError:
            pass
    return port


def main():
    port = get_port()
    killed = []
    if os.name == 'nt':
        out = subprocess.run(['netstat', '-ano', '-p', 'tcp'],
                             capture_output=True).stdout.decode('gbk', 'ignore')
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[3] == 'LISTENING' and parts[1].endswith(':' + port):
                pid = parts[4]
                if pid not in killed and pid != str(os.getpid()):
                    subprocess.run(['taskkill', '/PID', pid, '/F'], capture_output=True)
                    killed.append(pid)
    else:
        try:
            out = subprocess.run(['lsof', '-ti', 'tcp:%s' % port],
                                 capture_output=True, text=True).stdout
        except FileNotFoundError:
            out = subprocess.run(['fuser', '%s/tcp' % port],
                                 capture_output=True, text=True).stdout
        for pid in out.split():
            if pid.isdigit() and pid != str(os.getpid()):
                try:
                    os.kill(int(pid), 15)
                    killed.append(pid)
                except OSError:
                    pass
    if killed:
        print('已停止「党委组织员核查工作台」（端口 %s）' % port)
    else:
        print('没有发现运行中的核查工作台（端口 %s）' % port)


if __name__ == '__main__':
    main()