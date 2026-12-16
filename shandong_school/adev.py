# -*- coding: utf-8 -*-
"""adev -- 设备封装（REBUILT）

原文件在 2026-12-12 整理时被误归档删除，这里按全项目调用点重建：
需要的方法/属性 = adb_path / serial / is_online() / grab() / shell() / tap()

不依赖 airtest，直接用 adb，接口与原来保持一致。
"""
import os
import subprocess

import numpy as np

DEFAULT_ADB = r'C:\k\runbot\scrcpy\scrcpy-win64-v5.0.1\adb.exe'


class ShellResult(str):
    """既当字符串用，又能 `rc, out = d.shell(...)` 解包

    原版 adev 的 shell 返回 (rc, out) 元组，但 nav/accountflow 又直接当字符串用。
    重建时需要一个同时满足两边的类型，否则会 ValueError: too many values to unpack。
    """
    def __new__(cls, text='', rc=0):
        self = super().__new__(cls, text or '')
        self.rc = rc
        return self

    def __iter__(self):
        yield self.rc
        yield str(self)


class Device(object):
    def __init__(self, serial=None, adb_path=None):
        self.adb_path = adb_path or os.environ.get('ADB_PATH') or DEFAULT_ADB
        self.serial = serial or self._pick_serial()

    # ---------- 基础 ----------
    def _pick_serial(self):
        # ★ 2026-12-14：多设备环境（实机 + 网络 adb 的 BRA-AL00）下，
        # 不带 -s 的 adb 会直接报 more than one device，脚本全部失效。
        # 所以先认 ANDROID_SERIAL，并确认它真在在线列表里。
        want = (os.environ.get('ANDROID_SERIAL') or '').strip()
        try:
            r = subprocess.run([self.adb_path, 'devices'],
                               capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15)
            online = [ln.split('\t')[0].strip()
                      for ln in (r.stdout or '').splitlines()[1:]
                      if '\tdevice' in ln]
            if want and want in online:
                return want
            for s in online:
                return s
        except Exception:
            pass
        return None

    def is_online(self):
        if not self.serial:
            return False
        try:
            out = self.shell('echo __ok__')
            return '__ok__' in (out or '')
        except Exception:
            return False

    # ---------- 命令 ----------
    def su(self, cmd, timeout=40):
        """兼容 devicespoof 的 device.su(cmd) 接口 -> (rc, out)"""
        return self.shell(cmd, su=True, timeout=timeout)

    def shell(self, cmd, su=False, timeout=40):
        c = cmd
        if su:
            c = "su -c '%s'" % cmd.replace("'", "'\\''")
        try:
            r = subprocess.run([self.adb_path, '-s', self.serial, 'shell', c],
                               capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
            out = (r.stdout or '') + (r.stderr or '')
            return ShellResult(out, r.returncode)
        except subprocess.TimeoutExpired:
            return ShellResult('', 124)
        except Exception as e:
            return ShellResult('', 1)

    def push(self, local, remote):
        try:
            subprocess.run([self.adb_path, '-s', self.serial, 'push', local, remote],
                           capture_output=True, timeout=120)
            return True
        except Exception:
            return False

    # ---------- 截图 ----------
    def grab(self):
        """返回 BGR numpy 数组，失败返回 None"""
        import cv2
        try:
            r = subprocess.run([self.adb_path, '-s', self.serial,
                                'exec-out', 'screencap', '-p'],
                               capture_output=True, timeout=30)
            if not r.stdout:
                return None
            return cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)
        except Exception:
            return None

    # ---------- 输入 ----------
    def tap(self, x, y):
        return self.shell('input tap %d %d' % (int(x), int(y)))

    def swipe(self, x1, y1, x2, y2, ms=300):
        return self.shell('input swipe %d %d %d %d %d' %
                          (int(x1), int(y1), int(x2), int(y2), int(ms)))


def main():
    d = Device()
    print('adb_path:', d.adb_path)
    print('serial  :', d.serial)
    print('online  :', d.is_online())
    img = d.grab()
    print('grab    :', None if img is None else img.shape)


if __name__ == '__main__':
    main()
