# -*- coding: utf-8 -*-
"""inject -- 可靠的坐标注入

唯一目标：**输入 (lat, lng)，闪动拿到的就是这个坐标。做不到就抛异常，绝不静默成功。**

--------------------------------------------------------------------------
三层保证
--------------------------------------------------------------------------
L1  文件写入精确
    单点写入 /data/system/lcs_path.txt，chcon + chown + chmod + mv 原子替换。
    回读文件逐位比对，不一致直接失败。

L2  模块投递精确
    模块（lab.lcsloc.inject）会 hook system_server 的 requestLocationUpdates，
    每次投递都在 logcat 打「投递 #N <lat>,<lng>」。
    本模块轮询 logcat，找到**写入时刻之后**、坐标等于目标的投递行才算成功。
    找不到就重写重试，重试耗尽抛 InjectError。

L3  闪动接收
    模块在 requestLocationUpdates 命中时按包名过滤（only=com.huachenjie.shandong_school），
    闪动一旦请求定位就必然拿到注入值。
    这一层由 L2 的「listener 捕获 pkg=...」日志佐证。

--------------------------------------------------------------------------
为什么不用 dumpsys location 判定
--------------------------------------------------------------------------
实测：连续注入 A..E 五个点，logcat 五味都精确，
但 `dumpsys location` 的 last location 一直停在 A 的值不动 602 米。
那玩意儿是某个 listener 的缓存，不是模块的最新投递。
拿它当判据会制造假失败。

--------------------------------------------------------------------------
已知边界（必须知道，否则会误判）
--------------------------------------------------------------------------
· 单点写入是「静止在该点」。闪动不做位移，里程不会涨。
  要移动请用 action.track.write 写多点轨迹。
· 模块只在闪动**请求定位**时投递。闪动在结算页/后台不请求时，
  文件已就位但不会立刻产生投递日志 —— 这时 L2 会超时，
  用 strict=False 可跳过 L2（只保证 L1），或者先让闪动回到跑步页。
"""
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
try:
    from adev import Device
except Exception:                                   # 允许只做纯文本操作
    Device = None

TRACK = '/data/system/lcs_path.txt'
TMP = '/data/local/tmp/_goto.txt'
SELABEL = 'u:object_r:system_data_file:s0'
ONLY = 'com.huachenjie.shandong_school'

M_PER_DEG = 111320.0
TOL_M = 1.0                 # 投递坐标允许误差（米）
DEFAULT_RETRY = 5


class InjectError(RuntimeError):
    pass


def _meters(a, b):
    import math
    dlat = (b[0] - a[0]) * M_PER_DEG
    dlng = (b[1] - a[1]) * M_PER_DEG * math.cos(math.radians(a[0]))
    return math.hypot(dlat, dlng)


def _phone_ms(d):
    rc, out = d.shell('date +%s%3N')
    try:
        return int((out or '0').strip())
    except Exception:
        return int(time.time() * 1000)


# ---------------------------------------------------------------- L1 写入
def _write_file(d, lat, lng, dt=1000):
    """单点写入。返回 True/False + 错误串"""
    lines = ['start=%d' % _phone_ms(d),
             'dt=%d' % dt,
             'push=%d' % dt,
             'loop=0',
             'only=%s' % ONLY,
             '%.7f,%.7f,2.80' % (lat, lng)]
    text = '\n'.join(lines) + '\n'
    cmd = ("su -c 'cat > %s.tmp"
           " && chcon %s %s.tmp"
           " && chown 1000:1000 %s.tmp"
           " && chmod 644 %s.tmp"
           " && mv %s.tmp %s'"
           % (TMP, SELABEL, TMP, TMP, TMP, TMP, TRACK))
    try:
        r = subprocess.run([d.adb_path, '-s', d.serial, 'shell', cmd],
                           input=text.encode('utf-8'),
                           capture_output=True, timeout=30)
    except Exception as e:
        return False, str(e)[:160]
    if r.returncode != 0:
        return False, (r.stderr or b'').decode('utf-8', 'replace')[:160]
    return True, ''


def _read_file(d):
    rc, out = d.shell('su -c "tail -1 %s"' % TRACK)
    try:
        p = (out or '').strip().split(',')
        return float(p[0]), float(p[1])
    except Exception:
        return None


# ---------------------------------------------------------------- L2 投递
def _recent_deliveries(d, n=40):
    """logcat 里最近的投递记录 [(lat,lng), ...]，最新在后"""
    rc, out = d.shell('logcat -d -v time 2>/dev/null | grep "投递 #" | tail -%d' % n)
    pts = []
    for line in (out or '').splitlines():
        m = re.search(r'投递 #\d+\s+([\d.]+),([\d.]+)', line)
        if m:
            pts.append((float(m.group(1)), float(m.group(2))))
    return pts


def _wait_delivered(d, tgt, timeout=13.0, poll=0.4):
    """轮询到出现「等于目标」的投递。返回 True/False"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        for p in reversed(_recent_deliveries(d)):
            if _meters(tgt, p) <= TOL_M:
                return True
        time.sleep(poll)
    return False


# ---------------------------------------------------------------- 公开 API
def goto(device, lat, lng, retry=DEFAULT_RETRY, strict=True, verbose=True,
         clear_log=True):
    """把位置注入到 (lat, lng)

    strict=True   要求 L1 和 L2 都通过（闪动必须真的收到了投递）
    strict=False  只要求 L1（文件写入正确）

    返回 dict: {'ok':bool, 'lat','lng','attempts','delivered':bool}

    失败抛 InjectError —— 绝不返回假成功。
    """
    d = device
    tgt = (float(lat), float(lng))
    last_err = ''
    delivered = False

    for attempt in range(1, retry + 1):
        if strict and clear_log:
            # 清空旧日志，保证后面看到的「投递」一定是本次写入产生的
            d.shell('logcat -c')
            time.sleep(0.25)
        ok, err = _write_file(d, tgt[0], tgt[1])
        if not ok:
            last_err = 'L1 写入失败: ' + err
            if verbose:
                print('    [attempt %d] %s' % (attempt, last_err), flush=True)
            time.sleep(1.0)
            continue

        # L1 回读校验（逐位）
        fp = _read_file(d)
        if fp is None or _meters(tgt, fp) > 0.05:
            last_err = 'L1 回读不符: %s' % (fp,)
            if verbose:
                print('    [attempt %d] %s' % (attempt, last_err), flush=True)
            continue

        if verbose:
            print('    [attempt %d] L1 ok  文件=%.7f,%.7f' % (attempt, fp[0], fp[1]),
                  flush=True)

        if not strict:
            return {'ok': True, 'lat': tgt[0], 'lng': tgt[1],
                    'attempts': attempt, 'delivered': False}

        # L2 投递校验
        if _wait_delivered(d, tgt, timeout=13.0):
            delivered = True
            if verbose:
                print('    [attempt %d] L2 ok  模块已投递 %.7f,%.7f'
                      % (attempt, tgt[0], tgt[1]), flush=True)
            return {'ok': True, 'lat': tgt[0], 'lng': tgt[1],
                    'attempts': attempt, 'delivered': True}

        last_err = 'L2 未看到投递（%.0fs 内）' % 13.0
        if verbose:
            print('    [attempt %d] %s，重试' % (attempt, last_err), flush=True)

    raise InjectError('注入失败 %.7f,%.7f：%s' % (tgt[0], tgt[1], last_err))


def current(device):
    """当前注入的坐标（文件末尾）"""
    return _read_file(device)


# ---------------------------------------------------------------- CLI
def main(argv):
    if Device is None:
        print('缺少 sb2.adb.device')
        return 2
    d = Device()
    if not d.is_online():
        print('手机不在线')
        return 2
    if len(argv) < 3:
        cur = current(d)
        print('当前: %s' % (('%.7f,%.7f' % cur) if cur else 'None'))
        print('用法: python inject.py <lat> <lng> [--loose]')
        return 0
    lat, lng = float(argv[1]), float(argv[2])
    loose = '--loose' in argv
    try:
        r = goto(d, lat, lng, strict=not loose)
        print('结果:', r)
        return 0
    except InjectError as e:
        print('失败:', e)
        return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))

# ---------------------------------------------------------------- 多点轨迹
# 原实现在 sb2/action/track/write.py（NAS 掉了），这里按同一格式重建。
#
# 文件格式（模块按这个读）：
#     start=<起始毫秒>
#     dt=<每点间隔毫秒>
#     push=<推送间隔>
#     loop=0
#     only=com.huachenjie.shandong_school
#     lat,lng,speed
#     ...
#
# 三条硬规则（踩过的坑）：
#   1) 必须 chcon u:object_r:system_data_file:s0，否则闪动读不到
#   2) 必须 mv 原子替换，cp 会被读到半个文件
#   3) start 必须用手机时间，用电脑时间会让 elapsed 异常、一进来就跳到末尾


def build_text(points, start_ms, dt_ms=900):
    lines = ['start=%d' % int(start_ms),
             'dt=%d' % int(dt_ms),
             'push=%d' % int(dt_ms),
             'loop=0',
             'only=%s' % ONLY]
    for p in points:
        lat, lng = float(p[0]), float(p[1])
        lines.append('%.7f,%.7f,2.80' % (lat, lng))
    return '\n'.join(lines) + '\n'


def push(device, text, tag='track', points=None, dt_ms=900, start_ms=None):
    """写多点轨迹。返回 (ok, err)"""
    d = device
    cmd = ("su -c 'cat > %s.tmp"
           " && chcon %s %s.tmp"
           " && chown 1000:1000 %s.tmp"
           " && chmod 644 %s.tmp"
           " && mv %s.tmp %s'"
           % (TMP, SELABEL, TMP, TMP, TMP, TMP, TRACK))
    try:
        r = subprocess.run([d.adb_path, '-s', d.serial, 'shell', cmd],
                           input=text.encode('utf-8'),
                           capture_output=True, timeout=40)
    except Exception as e:
        return False, str(e)[:160]
    if r.returncode != 0:
        return False, (r.stderr or b'').decode('utf-8', 'replace')[:160]
    return True, ''
