# -*- coding: utf-8 -*-
"""oneclick -- 唯一入口：全流程按死顺序执行，打卡没蓝就不许绕圈

为什么要有这个文件
------------------
之前失败的原因不是技术，是**顺序**：
    忘了先打卡，直接绕圈 -> 里程上去了但打卡点还是灰的 -> 白跑
靠"记住"不可靠，所以把顺序写成**硬门禁**：

    步骤1 进入跑步页
    步骤2 缩放到能看见打卡点
    步骤3 追点打卡，直到「打卡点」变蓝    <-- 不蓝就 return 2，绝不往下走
    步骤4 绕圈补里程，直到「公里数」变蓝
    全程：校验弹窗秒点（KPM 需常驻）

用法
    python oneclick.py            # 全流程
    python oneclick.py --no-enter # 已经在跑步页时只做 2-4
    python oneclick.py --no-enter --no-checkin   # 无打卡点的场地（如南昌理工）：跳过 2/3，直接补里程
"""
import math
import os
import sys
import time

import cv2
import numpy as np   # 2026-12-16: _dialog_kind 用了 np.fromfile，之前没 import numpy → NameError 被 except 吞掉

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import accountflow as AF
import adev
import inject
import pinstat
import vision as V

M_PER_DEG = 111320.0
CX, CY = 540, 1195
M_PER_PX = 0.055
TIP = 62
from fence import CENTER, RA, RB, HALF_E, HALF_N
# 打卡阶段的安全网（米）。实测结论（2026-12-14）：
#   fence.py 的 ±20/±30 是标定前的老值，App 并未在「东 52m」处报离开围栏，
#   说明真实可跑区远大于此。26/36/48/58 都会把追点行程截断 -> 永远打不到卡。
# 这里只做「跑飞了」的安全网，真正的越界判据交给 App 的「离开围栏」提示。
GUARD_E, GUARD_N = 85.0, 100.0   # 2026-12-16：45 仍太紧（打卡点在第 3 个在东>>45m），实图看围栏远大于 20x30
LAP_SPEED = 4.00        # 2026-12-14：实测模块本次几乎不限流，7.00 -> App 侧 5.85 m/s（02'51"）超上限；4.00 落地约 3.3 m/s（05'00"），留余量
ARC_DUR = 1.2             # 每轮推送的弧长（秒）：播完再重算方向
ARC_DT = 300              # 弧内每点间隔（毫秒）
CHASE_SPEED = 4.00        # 推送速度(m/s)。限流约48%，实际约2.4m/s > 2.08 下限；2.60 时实测只有 1.0m/s 会被判「跑太慢」
ROW_KM, ROW_CP, ROW_PACE = 252, 302, 353
ICON_X = 81
PATCH = 16
SHOTDIR = os.path.join(HERE, 'sb_shots', 'oc')


def log(m):
    print('  %s' % m, flush=True)


def title(m):
    print()
    print('=' * 52, flush=True)
    print(m, flush=True)
    print('=' * 52, flush=True)


def blue(img, y):
    y0, y1 = max(0, y - PATCH), min(img.shape[0], y + PATCH)
    x0, x1 = max(0, ICON_X - PATCH), min(img.shape[1], ICON_X + PATCH)
    p = img[y0:y1, x0:x1]
    if p.size == 0:
        return False
    b = p[:, :, 0].astype(int)
    g = p[:, :, 1].astype(int)
    r = p[:, :, 2].astype(int)
    return int(((b > 140) & (b - r > 60) & (g > 90)).sum()) > 12


def save(img, name):
    os.makedirs(SHOTDIR, exist_ok=True)
    cv2.imencode('.png', img)[1].tofile(os.path.join(SHOTDIR, name))


def _perm_allow(d, img, cnt):
    """MIUI 相机授权弹窗（人脸校验拉起相机时出现）→ 点「仅在使用中允许」。

    2026-12-15 实测：校验弹窗点开后先弹系统相机权限页
    （拒绝 / 本次运行允许 / 仅在使用中允许）。不点它，人脸页永远起不来。
    返回 True 表示已点掉。
    """
    b = None
    try:
        b = V.perm_allow_button(img)
    except Exception:
        b = None
    if not b:
        return False
    log('*** 授权弹窗 -> 点「仅在使用中允许」(%d,%d) ***' % (b[0], b[1]))
    if img is not None:
        save(img, 'perm_%02d.png' % cnt)
    d.tap(b[0], b[1])
    time.sleep(1.5)
    return True


def _guide_advance(d, img):
    """「跑步指引」首次引导弹窗（新号首跑 1/3→2/3→3/3）→ 点黑色胶囊按钮。"""
    b = None
    try:
        b = V.guide_button(img)
    except Exception:
        b = None
    if not b:
        return False
    log('*** 跑步指引弹窗 -> 点「下一步/我知道了」(%d,%d) ***' % (b[0], b[1]))
    save(img, 'guide_%s.png' % time.strftime('%H%M%S'))
    d.tap(b[0], b[1])
    time.sleep(1.5)
    return True


def try_face(d, img, cnt):
    """校验弹窗 -> 立刻点，返回 True 表示本次处理了弹窗"""
    try:
        kind = V.detect_alert(img)
        btn = V.face_button(img)
    except Exception:
        return False
    if btn and kind in ('face', 'dialog'):
        log('*** 校验弹窗 -> 立刻点 (%d,%d) ***' % (btn[0], btn[1]))
        save(img, 'face_%02d_btn.png' % cnt)
        # 2026-12-16：把校验过程录屏（15s），供复盘
        try:
            import subprocess as _sp
            _sp.Popen([d.adb_path, '-s', d.serial, 'shell', 'screenrecord', '--time-limit', '15',
                       '/sdcard/verify_%02d.mp4' % cnt])
        except Exception:
            pass
        d.tap(btn[0], btn[1])
        time.sleep(2.0)
        perm_ok = False
        for k in range(4):
            time.sleep(1.5)
            im2 = d.grab()
            if im2 is not None:
                save(im2, 'face_%02d_cam%d.png' % (cnt, k))
            if not perm_ok:
                perm_ok = _perm_allow(d, im2, cnt)
        if not perm_ok:
            _perm_allow(d, d.grab(), cnt)
        try:
            import subprocess as _sp
            d.shell('pkill -INT screenrecord')
            time.sleep(1.0)
            outp = os.path.join(HERE, 'sb_shots', 'oc', 'verify_%02d.mp4' % cnt)
            _sp.run([d.adb_path, '-s', d.serial, 'pull', '/sdcard/verify_%02d.mp4' % cnt, outp],
                    capture_output=True, timeout=60)
            log('  校验录屏 -> %s' % outp)
        except Exception:
            pass
        return True
    return False


# ---------------- 步骤 2：缩放到能看见打卡点 ----------------
def zoom_to_pins(d, want=1, max_step=10):
    """缩放到能看见至少 want 个打卡点。**双向搜索**，返回 True/False。

    2026-12-13 事故：只朝一个方向缩（in），连缩 11 次把地图缩到了整个亚洲
    （截图里能看到俄罗斯/印尼/澳大利亚），打卡点全跑出视野，随后 do_checkin
    在没有目标的情况下盲推位置，直接把位置推出围栏 → 「离开围栏了」。

    修复：
      1. 缩小最多 4 次，找不到就反向放大 5 次（可能是初始就在很近的级别）；
      2. **返回值必须检查**，调用方不许在失败时继续；
      3. 打印每次的缩放级别信号（点的数量 + 能否看到自己），便于事后排查。
    """
    os.environ.setdefault('ANDROID_SERIAL', 'b5536e19')
    os.environ['PATH'] = (r'C:\k\runbot\scrcpy\scrcpy-win64-v5.0.1'
                          + os.pathsep + os.environ.get('PATH', ''))
    from airtest.core.api import connect_device
    dev = connect_device('Android:///b5536e19?touch_method=MAXTOUCH')

    def probe():
        img = d.grab()
        if img is None:
            return -1, []
        st = pinstat.pin_state(img)
        return len(st), st

    def pinch(direction):
        try:
            dev.pinch(center=(540, 1170), percent=0.18,
                      duration=0.55, steps=10, in_or_out=direction)
        except Exception as e:
            log('  捏合异常 %s' % e)
        time.sleep(1.3)

    # ★ 初始检查要"等"，不能一上来就缩（2026-12-13 教训）
    # 实测：刚进跑步页时地图还没渲染，第一张截图必然 0 个点；
    # 一缩反而把本来就在视野里的点缩没了（点距自己只有 100px 时最明显）。
    n, st = 0, []
    for attempt in range(4):
        n, st = probe()
        log('  初始检查 %d/4：%d 个点 %s'
            % (attempt + 1, n, [(p['x'], p['y']) for p in st][:3]))
        if n >= want:
            return True
        if attempt < 3:
            time.sleep(2.0)     # 等地图刷新
    log('  初始没点，开始尝试缩放')

    # 2026-12-16 复盘：0 点时常见原因是地图被缩到市级/亚洲级（红针聚成「红圈 3」气泡）。
    # 这时必须先「拉近」(out) 把点拆成独立红针，再反向缩小。之前一上来就 pinch in，
    # 把本来还有救的视野直接缩到亚洲（实测 17:52 就这样），后面全乱。
    for i in range(6):
        pinch('out')
        n, st = probe()
        log('  拉近 %d/6：%d 个点 %s' % (i + 1, n, [(p['x'], p['y']) for p in st][:3]))
        if n >= want:
            return True
    for i in range(1):
        pinch('in')
        n, st = probe()
        log('  反缩 %d：%d 个点 %s' % (i + 1, n, [(p['x'], p['y']) for p in st][:3]))
        if n >= want:
            return True

    log('  ✗ 拉近 6 次 + 反缩 1 次仍无独立打卡点')
    return False


# ---------------- 独立捏合（zoom_to_pins 与 do_checkin 共用） ----------------
_PINCH_DEV = None


def pinch_once(d, direction='in', percent=0.18):
    """做一次双指缩放。direction='in' = 拉远（缩小地图），'out' = 拉近。

    只允许 Airtest MAXTOUCH：minitouch / sendevent 在闪动上都不生效（实测）。
    """
    global _PINCH_DEV
    os.environ.setdefault('ANDROID_SERIAL', 'b5536e19')
    os.environ['PATH'] = (r'C:\k\runbot\scrcpy\scrcpy-win64-v5.0.1'
                          + os.pathsep + os.environ.get('PATH', ''))
    if _PINCH_DEV is None:
        from airtest.core.api import connect_device
        _PINCH_DEV = connect_device('Android:///b5536e19?touch_method=MAXTOUCH')
    try:
        _PINCH_DEV.pinch(center=(540, 1170), percent=percent,
                         duration=0.55, steps=10, in_or_out=direction)
    except Exception as e:
        log('  捏合异常 %s' % e)
    time.sleep(1.3)


def _phone_ms(d):
    """手机侧毫秒时间戳（轨迹文件的 start= 必须用它，用电脑时间会跳点）"""
    try:
        rc, out = d.shell('date +%s%3N')
        return int((out or '0').strip())
    except Exception:
        return int(time.time() * 1000)


def push_track(d, pts, dt_ms=300):
    """推一段多点轨迹。pts = [(lat,lng), ...]

    为什么不再用单点：单点 + 0.8s 一拍，App 看到的是「一跳一跳」的直线段，
    轨迹就是锯齿和瞬移。改成每轮 4 个点（0.3s 一个）的短弧，App 顺着播，
    才是连续位移；播完立刻重算方向，就形成闭环修正。
    """
    if not pts:
        return False
    text = inject.build_text(pts, _phone_ms(d), dt_ms=dt_ms)
    ok, err = inject.push(d, text, tag='arc', dt_ms=dt_ms)
    if not ok and err:
        log('    轨迹推送失败: %s' % err)
    return ok


def wait_reflect(d, sx, sy, timeout=15.0, min_px=8):
    """等「自己」的像素位置真的动了，再进入下一轮决策。

    2026-12-14 实测：注入后 App 要 2~3 秒才把标记挪过去。
    不等就会在旧画面上重复加速，形成正反馈 —— 这就是「明明目标在右，
    却一路往东南冲、出界、再被拉回来」的真正原因。
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.35)
        img = d.grab()
        if img is None:
            continue
        me = V.find_self(img)
        if me and math.hypot(me[0] - sx, me[1] - sy) >= min_px:
            return True
    return False


def bearing_arc(cur, ang, speed, dur=1.2, dt_ms=300):
    """从 cur 沿 ang 生成一段直线短弧的点列"""
    n = max(2, int(round(dur * 1000.0 / dt_ms)))
    step_m = speed * (dt_ms / 1000.0)
    lat, lng = cur
    pts = []
    for _ in range(n):
        lat += math.sin(ang) * step_m / M_PER_DEG
        lng += math.cos(ang) * step_m / (M_PER_DEG * math.cos(math.radians(lat)))
        pts.append((lat, lng))
    return pts


# ---------------- 步骤 3：追点打卡（硬门禁） ----------------

def _dialog_kind(img):
    """识别屏幕中部的红色提示弹窗：'fence'=离开围栏了 / 'slow'=跑太慢了 / 'other' / None"""
    try:
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        H, W = img.shape[:2]
        c = hsv[int(H * 0.30):int(H * 0.58), int(W * 0.15):int(W * 0.85)]
        m = cv2.inRange(c, (0, 120, 120), (8, 255, 255)) | cv2.inRange(c, (170, 120, 120), (180, 255, 255))
        if m.mean() <= 60:
            return None
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        best, kind = 0.0, None
        for name, f in (('fence', 'dlg_fence_title.png'), ('slow', 'dlg_slow_title.png')):
            fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates', f)
            t = cv2.imdecode(np.fromfile(fp, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            if t is None:
                continue
            r = float(cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED).max())
            if r > best:
                best, kind = r, name
        if best > 0.6:
            return kind
        return 'other'
    except Exception:
        return None


def do_checkin(d, budget=None):
    """追打卡点直到「打卡点」变蓝。

    budget=None 时按红针数量动态给预算：
        1 个点 300s / 2 个 500s / 3 个 700s（上限 900s）
    实测（2026-12-13）：1 个点 109s 通过；3 个点用固定 300s 会在门禁上失败。

    目标迟滞：只朝"最近的红针"走，但**新目标必须明显更近（HYS 像素）才切换**，
    否则两个点会互相把目标抢走，原地摇摆 —— 这是 3 点单失败的真正原因。
    """
    HYS = 70.0            # 迟滞阈值：新目标比当前目标近 70px 以上才换
    t0 = time.time()
    prev = time.time()
    ang = 0.0
    target = None         # 屏幕坐标（含 TIP 偏移）
    tgt_d = 1e9           # 当前锁定目标到屏幕中心的距离
    faces = 0
    badge = None
    cur = inject.current(d)
    # 2026-12-16：上一单失败/结束时注入位置可能停在围栏外（新单继承 -> App 弹「离开围栏了」）。
    # 起点若偏离中心 >25m 就先回场地中心，保证新一单从安全点开始。
    try:
        _de0 = (cur[1] - CENTER[1]) * M_PER_DEG * math.cos(math.radians(cur[0]))
        _dn0 = (cur[0] - CENTER[0]) * M_PER_DEG
        if abs(_de0) > 25.0 or abs(_dn0) > 25.0:
            log('  起始位置偏 (东%.0f 北%.0f)m -> 回中心' % (_de0, _dn0))
            inject.goto(d, CENTER[0], CENTER[1], strict=False, verbose=False)
            cur = (CENTER[0], CENTER[1])
            time.sleep(1.5)
    except Exception:
        pass
    last_beat = 0.0
    # ★ 2026-12-14：App 跑动中会自动放大/平移，红针会跑出视野。
    # 盲推会让驱动越跑越偏（12-13 冲 97m 的事故就是这么来的），
    # 所以红针连续 2 拍消失就缩出一档，最多 3 次，冷却 12 秒。
    miss, zooms, last_zoom = 0, 0, 0.0
    last_self = None
    near_cnt = 0
    tgt_miss = 0
    stall = 0
    deadline = t0 + (budget if budget else 3600.0)
    last_zoom = t0

    while time.time() < deadline:
        now = time.time()
        dt = min(2.5, max(0.2, now - prev))
        prev = now

        img = None
        try:
            img = d.grab()
        except Exception:
            pass
        if img is None:
            time.sleep(0.5)
            continue

        faces += 1 if try_face(d, img, faces + 1) else 0
        if faces and time.time() - now < 0.1:
            prev = time.time()
            continue

        # 系统相机授权弹窗（人脸校验拉起相机时出现）：点「仅在使用中允许」
        if _perm_allow(d, img, faces):
            prev = time.time()
            continue

        # 首次「跑步指引」引导弹窗（新号首跑 1/3→2/3→3/3）：点胶囊按钮
        if _guide_advance(d, img):
            prev = time.time()
            continue

        # 人脸校验徽章：绿=已通过 / 黄=未通过
        try:
            fb = V.face_badge(img)
        except Exception:
            fb = None
        if fb != badge:
            badge = fb
            if fb == 'green':
                log('  人脸校验徽章: 绿 -> 已通过')
            elif fb == 'yellow':
                log('  人脸校验徽章: 黄 -> 未通过')

        if blue(img, ROW_CP):
            log('打卡点已变蓝 ✓')
            return True

        # 2026-12-16：红色提示框会盖住地图（红针/自己全检不到）。按文案分开处理。
        dk = _dialog_kind(img)
        if dk == 'fence':
            log('  !! 「离开围栏了」弹窗 -> 点 X + 朝中心走回')
            d.tap(533, 1500)
            time.sleep(0.8)
            _de2 = (cur[1] - CENTER[1]) * M_PER_DEG * math.cos(math.radians(cur[0]))
            _dn2 = (cur[0] - CENTER[0]) * M_PER_DEG
            if abs(_de2) > 1 or abs(_dn2) > 1:
                _pts = bearing_arc(cur, math.atan2(-_dn2, -_de2), CHASE_SPEED, dur=ARC_DUR, dt_ms=ARC_DT)
                if push_track(d, _pts, dt_ms=ARC_DT):
                    cur = _pts[-1]
            time.sleep(1.0)
            continue
        elif dk == 'slow':
            log('  !! 「跑太慢了」弹窗 -> 沿当前方向加速跑（不 pinch、不拉回）')
            pts = bearing_arc(cur, ang, CHASE_SPEED, dur=ARC_DUR, dt_ms=ARC_DT)
            if push_track(d, pts, dt_ms=ARC_DT):
                cur = pts[-1]
            time.sleep(0.5)
            continue
        elif dk == 'other':
            log('  !! 未知红框弹窗 -> 点 X 关闭继续')
            d.tap(533, 1500)
            time.sleep(0.8)
            continue

        # ★ 出围栏保护（2026-12-13 加）
        # 实测：追点时会冲过南边界 97 米，App 弹「离开围栏」大红框，
        # 那个框正好压住地图中央，find_self 随即返回 None，
        # 驱动回落到硬编码 (540,1195) 兜底值 -> 方向彻底失效 -> 越跑越远。
        # 所以必须每轮检查，一出界立刻拉回中心，绝不带着错误基准继续推。
        try:
            _de = (cur[1] - CENTER[1]) * M_PER_DEG * math.cos(math.radians(cur[0]))
            _dn = (cur[0] - CENTER[0]) * M_PER_DEG
            if abs(_de) > GUARD_E or abs(_dn) > GUARD_N:
                # 2026-12-16：不再 inject.goto 瞬移回中心（用户看到“隔一会儿瞬移”）。
                # 朝中心方向小步走回去，一弧一段。
                log('  !! 出围栏 (东%.0f 北%.0f)m -> 走回中心（不瞬移）' % (_de, _dn))
                _ang_back = math.atan2(-_dn, -_de)
                _pts = bearing_arc(cur, _ang_back, CHASE_SPEED, dur=ARC_DUR, dt_ms=ARC_DT)
                if push_track(d, _pts, dt_ms=ARC_DT):
                    cur = _pts[-1]
                time.sleep(0.6)
                continue
        except Exception:
            pass

        st = pinstat.pin_state(img)
        reds = [s for s in st if s['state'] == 'red']

        # ★ 关键：用「自己」的真实屏幕位置算方向，不能用屏幕中心
        # 2026-12-13 事故：CX,CY=(540,1195) 是硬编码的屏幕中心，实测自己在 (534,919)，
        # y 差 277px → 方向反 180° → 越追越远、红针跑出视野、最后冲出围栏。
        self_xy = None
        try:
            self_xy = V.find_self(img)
        except Exception:
            pass
        # ★ 2026-12-14 实测纠正：跑单页地图**不跟随**自己！
        #   注入 25m 西 -> 自己像素 (544,1173) -> (389,1173)，红针坐标不动。
        #   所以「偏离屏幕中心」是正常的，绝不能回落中心（那是把真位移当误检）。
        #   只做时间连续性：与上一帧相差过大就判误检（橙色校验图标会偶尔被当成自己）。
        if self_xy:
            if last_self and math.hypot(self_xy[0] - last_self[0],
                                        self_xy[1] - last_self[1]) > 220.0:
                sx, sy = last_self
            else:
                sx, sy = self_xy
                last_self = (sx, sy)
        elif last_self:
            sx, sy = last_self
        else:
            sx, sy = CX, CY

        if reds:
            # ★ 排除「自己」被误判成红针（2026-12-13 关键修复）
            # 自己的橙色水滴 H 值可能落进 pinstat 的红色区间（H 0~10 / 168~180），
            # 于是最近的红针永远是"自己"，锁定目标距离恒定 124px，原地打转。
            if self_xy:
                reds = [s for s in reds
                        if math.hypot(s['x'] - sx, s['y'] - sy) > 25.0]
                if not reds:
                    log('  红针全在自己附近（误检），忽略')
        if reds:
            # 首次看到红针时，按数量把预算抬到够用
            if budget is None:
                budget = min(900.0, 300.0 + 200.0 * max(0, len(reds) - 1))
                deadline = time.time() + budget
                log('  预算 -> %.0fs（红针 %d 个）' % (budget, len(reds)))
            miss = 0
            # ★ 2026-12-14 顺序修正：打卡必须按 1->2->3，App 用「请前往打卡点」
            # 气泡的尾巴指向当前该去的那个点。之前按「最近红针」选，会一直追 2/3 号，
            # 1 号不动就永远不判定。这里优先按气泡方向选，取不到才回落到最近。
            cand = None
            try:
                bub = V.find_bubble(img)
            except Exception:
                bub = None
            if bub and reds:
                bx, by, tx, ty = bub
                best = None
                for s in reds:
                    dx, dy = s['x'] - bx, s['y'] - by
                    dd = math.hypot(dx, dy)
                    if dd < 1.0:
                        continue
                    cos = (dx * tx + dy * ty) / dd
                    if cos < 0.55:          # 方向明显不符，不是它
                        continue
                    score = dd - 60.0 * cos   # 距离为主、方向为辅
                    if best is None or score < best[0]:
                        best = (score, s)
                if best:
                    cand = best[1]
                    log('  按气泡选点 (%d,%d)' % (cand['x'], cand['y']))
            if cand is None:
                cand = min(reds, key=lambda s: math.hypot(s['x'] - sx, s['y'] - sy))
                log('  无气泡，回落到最近红针 (%d,%d)' % (cand['x'], cand['y']))
            cd = math.hypot(cand['x'] - sx, cand['y'] - sy)
            # 迟滞：只在明显更近时才改目标，避免多点互相抢目标导致原地摇摆
            # ★ 2026-12-14：如果锁定的那个点已经不在红针里（变绿了），立刻换下一个，
            # 不要被迟滞咬住原地等。
            if target is not None:
                still = [s for s in reds
                         if math.hypot(s['x'] - target[0], s['y'] - (target[1] - TIP)) < 70.0]
                if still:
                    tgt_miss = 0
                else:
                    tgt_miss += 1
                    if tgt_miss >= 3:
                        gnear = [s for s in st if s.get('state') == 'green'
                                 and math.hypot(s['x'] - target[0],
                                                s['y'] - (target[1] - TIP)) < 70.0]
                        if gnear:
                            log('  目标已变绿（连续%d帧确认），切换下一个点' % tgt_miss)
                        else:
                            log('  目标连续 %d 帧没检出（非变绿）→ 重新选点' % tgt_miss)
                        target = None
                        tgt_d = 1e9
                        tgt_miss = 0
            if target is None or cd + HYS < tgt_d:
                target = (cand['x'], cand['y'] + TIP)
                tgt_d = cd
                log('  锁定目标 d=%.0fpx' % cd)
                near_cnt = 0
                tgt_miss = 0
        else:
            # 红针全消失。两条原因要分开：
            #   a) 真的打完了（点名蓝了）——上面 blue(ROW_CP) 已能判出；
            #   b) App 自动放大把点推出视野 —— 2026-12-14 实测确认存在，
            #      这也是 3 点单反复失败的机理：盲推 -> 越跑越偏 -> 冲出围栏。
            # 对策：连续 2 拍没点才缩一次，冷却 12s，最多 3 次；缩完再判。
            miss += 1
            if miss == 2:
                log('  红针=0 连续 2 拍')
            # 2026-12-16：红针被 App 自动放大挤出视野时，手工 pinch 0.18 能找回（当天实测）。
            # 自动拉远一次（冷却 10s，最多 5 次），成功则下轮照常瞄点；失败才继续盲推。
            if miss >= 2 and (now - last_zoom) > 10.0 and zooms < 2:
                zooms += 1
                last_zoom = time.time()
                log('  !! 红针丢失 -> pinch 拉近找回（第 %d 次）' % zooms)
                pinch_once(d, 'out', 0.18)
                miss = 0
                target = None
                tgt_d = 1e9
                continue
            target = None
            tgt_d = 1e9

        if now - last_beat >= 10.0:
            last_beat = now
            log('  %3.0fs 红%d 绿%d 已跑%.0fm  self@(%d,%d)'
                % (now - t0, len(reds),
                   sum(1 for s in st if s['state'] == 'green'),
                   time.time() - t0, int(sx), int(sy)))

        if target is not None:
            # ★ 方向 = 从「自己」指向「目标」，每一轮都重算（这就是闭环修正）
            dpx, dpy = target[0] - sx, target[1] - sy
            n = math.hypot(dpx, dpy)
            if n > 1:
                ang = math.atan2(-dpy, dpx)

        # ★ 贴近目标就不要再冲：停住让它判定（App 是按位置判定的）
        if target is not None:
            _d = math.hypot(target[0] - sx, target[1] - sy)
            if _d < 60.0:
                near_cnt += 1
                log('    到点附近（%.0fpx），停 1.5s 等判定' % _d)
                time.sleep(1.5)
                if near_cnt < 3:
                    continue
                log('    !! 连续 %d 次到点附近仍未判定 -> 不再死等，继续靠近' % near_cnt)
                near_cnt = 0

        # 连续推进：一次给 1.2 秒的短弧，然后**等它真的画出来**再重算方向
        pts = bearing_arc(cur, ang, CHASE_SPEED, dur=ARC_DUR, dt_ms=ARC_DT)
        if push_track(d, pts, dt_ms=ARC_DT):
            cur = pts[-1]
        if not wait_reflect(d, sx, sy):
            log('    位置未刷新（超时），本轮不加速')
            stall += 1
            if stall >= 2:
                log('    !! 连续 %d 轮位置未刷新 -> 停推 3s 等 App 刷新' % stall)
                time.sleep(3.0)
                stall = 0
        else:
            stall = 0

    ok = blue(d.grab(), ROW_CP)
    if not ok:
        log('!! ERROR 打卡失败：%ds 内「打卡点」没有变蓝（红针剩余 %d）' % (int(time.time() - t0), len(reds) if 'reds' in locals() else -1))
    return ok


# ---------------- 步骤 4：绕圈补里程 ----------------
def ellipse_point(s):
    n = 400
    total, prev, pts = 0.0, None, []
    for i in range(n + 1):
        th = 2 * math.pi * i / n
        p = (RA * math.cos(th), RB * math.sin(th))
        if prev is not None:
            total += math.hypot(p[0] - prev[0], p[1] - prev[1])
        pts.append((total, p))
        prev = p
    target = s % total
    for i in range(1, len(pts)):
        if pts[i][0] >= target:
            s0, p0 = pts[i - 1]
            s1, p1 = pts[i]
            t = (target - s0) / max(1e-9, (s1 - s0))
            return (p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t)
    return pts[-1][1]


def _ellipse_lat_lng(s_m):
    de, dn = ellipse_point(s_m)
    return (CENTER[0] + dn / M_PER_DEG,
            CENTER[1] + de / (M_PER_DEG * math.cos(math.radians(CENTER[0]))))


def nearest_s(lat, lng):
    """当前坐标在椭圆上最接近的弧长参数（米）"""
    N = 240
    best = (1e18, 0.0)
    for i in range(N):
        s = 115.0 * i / N
        p = _ellipse_lat_lng(s)
        dn = (lat - p[0]) * M_PER_DEG
        de = (lng - p[1]) * M_PER_DEG * math.cos(math.radians(lat))
        d = dn * dn + de * de
        if d < best[0]:
            best = (d, s)
    return best[1]


def approach_to(d, cur, target, speed=LAP_SPEED, n=5, dt_ms=250):
    """从 cur 平滑走到 target（分 n 段），返回 target。

    没有这一步，补里程第一帧会从打卡点的位置直接跳到椭圆起点 ——
    就是用户看到的「打卡成功后瞬移回去」。
    """
    lat0, lng0 = cur
    lat1, lng1 = target
    pts = []
    for i in range(1, n + 1):
        k = i / float(n)
        pts.append((lat0 + (lat1 - lat0) * k, lng0 + (lng1 - lng0) * k))
    push_track(d, pts, dt_ms=dt_ms)
    time.sleep(max(0.6, n * dt_ms / 1000.0))
    return target


def do_laps(d, budget=1500.0, start=None):
    cur = start
    s = 0.0
    t0 = time.time()
    prev = time.time()
    faces = 0
    badge = None
    last_beat = 0.0

    if cur:
        s = nearest_s(cur[0], cur[1])
        log('  接上椭圆：起始弧长 %.0fm / 115m' % s)
        cur = approach_to(d, cur, _ellipse_lat_lng(s))

    while time.time() - t0 < budget:
        now = time.time()
        dt = min(4.0, max(0.3, now - prev))
        prev = now

        img = None
        try:
            img = d.grab()
        except Exception:
            pass
        if img is not None:
            if try_face(d, img, faces + 1):
                faces += 1
                prev = time.time()
                continue
            # 系统相机授权弹窗（人脸校验拉起相机时出现）：点「仅在使用中允许」
            if _perm_allow(d, img, faces):
                prev = time.time()
                continue
            # 首次「跑步指引」引导弹窗（新号首跑 1/3→2/3→3/3）：点胶囊按钮
            if _guide_advance(d, img):
                prev = time.time()
                continue
            # 人脸校验徽章：绿=已通过 / 黄=未通过
            try:
                fb = V.face_badge(img)
            except Exception:
                fb = None
            if fb != badge:
                badge = fb
                if fb == 'green':
                    log('  人脸校验徽章: 绿 -> 已通过')
                elif fb == 'yellow':
                    log('  人脸校验徽章: 黄 -> 未通过')
            if now - last_beat >= 10.0:
                last_beat = now
                done = blue(img, ROW_KM)
                if done and (now - t0) < 5.0:
                    done = False        # 2026-12-16：开局误判 True（zlr run1 1s 就 True）
                log('  %3.0fs 跑过%.0fm 圈%.1f 校验%d次 公里数=%s'
                    % (now - t0, s, s / 115.0, faces, done))
                save(img, 'lap_%s.png' % time.strftime('%H%M%S'))
                if done:
                    time.sleep(1.0)
                    img2 = d.grab()
                    if img2 is not None and blue(img2, ROW_KM):
                        return True
                # 2026-12-16：南昌理工界面「公里数」指示不变蓝，App 到 2km 会自动提交
                try:
                    act = AF.act_of(d)
                    if 'SunshineRunSuccessActivity' in act:
                        log('  App 已自动提交成功（SunshineRunSuccessActivity）→ 里程达标')
                        return True
                except Exception:
                    pass

        # 连续推椭圆短弧：把接下来 1.2 秒的弧一次给出去，App 顺着播，轨迹不再折线
        n_seg = max(2, int(round(ARC_DUR * 1000.0 / ARC_DT)))
        pts = []
        for _ in range(n_seg):
            s += LAP_SPEED * (ARC_DT / 1000.0)
            de, dn = ellipse_point(s)
            pts.append((CENTER[0] + dn / M_PER_DEG,
                        CENTER[1] + de / (M_PER_DEG * math.cos(math.radians(CENTER[0])))))
        push_track(d, pts, dt_ms=ARC_DT)

        el = time.time() - now
        if el < ARC_DUR:
            time.sleep(ARC_DUR - el)

    ok = blue(d.grab(), ROW_KM)
    if not ok:
        log('!! ERROR 里程失败：%ds 内「公里数」没有变蓝（跑过 %.0fm）' % (int(time.time() - t0), s))
    return ok


def main():
    skip_enter = '--no-enter' in sys.argv
    no_checkin = '--no-checkin' in sys.argv   # 无打卡点要求的场地（如南昌理工）
    d = adev.Device()

    title('步骤1  确认在跑步页')
    a = AF.act_of(d)
    log('当前: %s' % a[-34:])
    if 'SunshineRun' not in a:
        if skip_enter:
            log('不在跑步页，终止')
            return 2
        log('不在跑步页，请先跑 FreshWithKpm / 手动进入')
        return 2
    log('OK')

    if no_checkin:
        log('--no-checkin：跳过 步骤2/3（该场地成绩条件没有「打卡点」）')
    else:
        title('步骤2  缩放到能看见打卡点')
        # ⚠ 必须检查返回值：找不到打卡点时绝不能继续（否则会盲推位置冲出围栏）
        if not zoom_to_pins(d, want=1):
            log('!! 缩放失败：视野里找不到任何打卡点')
            log('!! 拒绝继续 —— 继续追会盲推位置，直接把位置推出围栏')
            return 2
        img = d.grab()
        if img is not None:
            save(img, 'zoom_done.png')
        log('缩放完成')

        title('步骤3  打卡（硬门禁：不蓝不往下走）')
        if not do_checkin(d, budget=None):   # None = 按红针数动态 300/500/700s，写死 300 是 3 点单必败的原因
            log('!! 打卡没完成，「打卡点」未变蓝')
            log('!! 按照硬性顺序，拒绝进入绕圈步骤')
            return 3
        log('打卡完成 ✓  可以进下一步')

    title('步骤4  绕圈补里程')
    start_xy = inject.current(d)
    log('当前坐标 %s -> 从当前位置接上椭圆' % (start_xy,))
    ok = do_laps(d, budget=1500.0, start=start_xy)
    log('里程达标' if ok else '里程未达标')
    return 0 if ok else 4


if __name__ == '__main__':
    sys.exit(main())
