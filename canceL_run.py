# -*- coding: utf-8 -*-
"""canceL_run.py -- 往安卓模拟器里推坐标。

用 adb 的 emu geo fix 命令，一秒钟推一个点，位置就一点点往前挪。
"""
import math
import subprocess
import sys
import time

LAT_M = 111320.0

PORT = 5554
START_LAT = 30.274100
START_LNG = 120.155100
SPEED = 10.0          # 米每秒
MINUTES = 12


def geo_fix(lat, lng):
    # 注意顺序：geo fix 是 经度 纬度
    return subprocess.run(['adb', '-s', 'emulator-%d' % PORT,
                           'emu', 'geo', 'fix', '%.6f' % lng, '%.6f' % lat],
                          capture_output=True, text=True)


def main():
    lat, lng = START_LAT, START_LNG
    lm = 1.0 / (LAT_M * math.cos(math.radians(lat)))
    dlat = SPEED / LAT_M
    dlng = SPEED * lm

    total = 0.0
    t0 = time.time()
    while time.time() - t0 < MINUTES * 60:
        lat += dlat
        lng += dlng
        r = geo_fix(lat, lng)
        if r.returncode != 0:
            print('推坐标失败：', (r.stderr or r.stdout).strip()[:120])
            return 1
        total += SPEED
        print('\r%.6f, %.6f   %.0f m' % (lat, lng, total), end='')
        sys.stdout.flush()
        time.sleep(1.0)
    print('\n结束，共 %.0f m' % total)
    return 0


if __name__ == '__main__':
    sys.exit(main())
