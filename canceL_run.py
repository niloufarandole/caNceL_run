# -*- coding: utf-8 -*-
"""canceL_run.py -- 往安卓模拟器里推坐标，凑跑步里程。

用 adb 的 emu geo fix 命令，一秒钟推一个点，位置就一点点往前挪。
起点、速度、方向、时长都在 config.ini 里改。
"""
import argparse
import configparser
import math
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LAT_M = 111320.0


def load_ini(path):
    c = configparser.ConfigParser()
    c.read(path, encoding='utf-8')
    return c


def geo_fix(port, lat, lng):
    # 注意顺序：geo fix 是 经度 纬度，写反了位置会跑到海里去
    return subprocess.run(['adb', '-s', 'emulator-%d' % port,
                           'emu', 'geo', 'fix', '%.6f' % lng, '%.6f' % lat],
                          capture_output=True, text=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('-c', '--config', default=os.path.join(HERE, 'config.ini'))
    a = ap.parse_args()

    c = load_ini(a.config)
    port = c.getint('emulator', 'port', fallback=5554)
    lat = c.getfloat('run', 'start_lat')
    lng = c.getfloat('run', 'start_lng')
    speed = c.getfloat('run', 'speed', fallback=3.0)
    minutes = c.getfloat('run', 'minutes', fallback=12.0)
    heading = c.getfloat('run', 'heading', fallback=0.0)

    lm = 1.0 / (LAT_M * math.cos(math.radians(lat)))
    step = speed * 1.0                       # 一秒推一个点
    dlat = math.cos(math.radians(heading)) * step / LAT_M
    dlng = math.sin(math.radians(heading)) * step * lm

    print('模拟器端口 %d，速度 %.1f m/s，方向 %.0f 度，走 %.0f 分钟'
          % (port, speed, heading, minutes))
    total = 0.0
    t0 = time.time()
    try:
        while time.time() - t0 < minutes * 60:
            lat += dlat
            lng += dlng
            r = geo_fix(port, lat, lng)
            if r.returncode != 0:
                print('推坐标失败：', (r.stderr or r.stdout).strip()[:120])
                return 1
            total += step
            print('\r%.6f, %.6f   %.0f m' % (lat, lng, total), end='')
            sys.stdout.flush()
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    print('\n结束，共 %.0f m' % total)
    return 0


if __name__ == '__main__':
    sys.exit(main())
