# -*- coding: utf-8 -*-
"""vision -- 本地视觉识别（替代 sb2.vision）

NAS（\\\\CloudNAS\\NAS）在 2026-12-09 夜里掉线，整个 module 目录读不到。
这里按今天逐张截图量出来的判据重建，每条阈值都标了出处。

--------------------------------------------------------------------------
一、自己（橙色水滴 + 白色半透明圆）
--------------------------------------------------------------------------
    正常       area 1638  58x67   ar 0.87  外圈白 0.56
    正常       area 1663  72x58   ar 1.24  外圈白 0.46
    正常       area 1661  58x76   ar 0.76  外圈白 0.41
    粘连扫码   area 8371  127x141 ar 0.90  外圈白 0.49   实测遇到过
    手指       area 4138  91x122  ar 0.74  外圈白 0.11   要排除
    暂停按钮   area 34560 220x220 ar 1.00               要排除
    左侧按钮   area  899  33x44   x=123                 要排除

    判据：area 1200~12000 且 side 45~160 且 ar 0.70~1.15
          且 外圈白>=0.40 且 cx>=0.25W 且 0.06H<=cy<=0.70H

    注意：手指的 ar 0.74 落在区间内，只靠 ar 分不开，
          真正的分界是「紧贴外圈的白」——自己在白圆里(0.41~0.57)，
          手指周围是肤色和远处浅色地图。
          外圈半径取 1.15 倍（不能取 1.6 倍，否则远处浅色地图会把
          手指的白占比抬到 0.69，反而认成自己）。

--------------------------------------------------------------------------
二、打卡点（红色水滴 + 白数字）
--------------------------------------------------------------------------
    打卡点本体  area 4000~8000   ar 0.75~0.90   圆度 0.7+
    气泡        area 13000~24000 ar 1.9~3.6     不是打卡点
    手指        area 4000~5000   ar 0.5~0.9      圆度 0.25
    出界弹窗    area 48 万+      圆度 0.5        必须靠面积上限挡掉

    判据：HSV 红两段 (0~12, 168~180)
          area 2000~15000
          r 30~80
          圆度 >= 0.62

    不认数字：原来的模板 cp_1/2/3.png 在 NAS 上，丢了。
    改为「离自己最近的红点」作为目标，物理上走到它就会打上卡。

--------------------------------------------------------------------------
三、围栏（蓝色多边形）
--------------------------------------------------------------------------
    蓝线 HSV (85~110, S>110, V>150)。
    用距离场取中心点的距离作 margin，Sobel 梯度反方向作朝内向量。
       margin > 220 不干预
       130~220      混 35% 朝内
        60~130      混 60% 朝内
         < 60       混 85% 朝内

--------------------------------------------------------------------------
四、弹窗分类（这里的坑最多）
--------------------------------------------------------------------------
    红色弹窗  red_ratio 0.44~0.48  -> red
    人脸校验  橙色**宽扁**大按钮    -> face
    普通白卡  white 0.33~0.85      -> dialog
    白底页面  white > 0.85         -> none

    **不要用白占比判 face。**
    闪动首页（"空空如也"那页）整体白到 0.96，中心和边缘都是白，
    任何基于白色的判据都会把它当成人脸弹窗。
    人脸弹窗真正硬的特征是那个橙色按钮：
        「暂停跑步并抽查」橙底白字，实心，ar 1.5~8.0，area > 8000
    跑步页的暂停按钮是正圆（ar≈1.0），不会被这条规则误命中。

    历史教训：2026-12-09 有一单跑到 1.953km、三个打卡点全绿勾、
    配速 06'00" 全部达标，最后判「系统检测到您未进行跑步校验」作废。
    根因就是当时 alert 把 walite 0.64 的人脸弹窗判成了 dialog，
    主循环只对 kind=='face' 调 faceguard，30 秒窗口内一次都没点。
"""
import os
import cv2
import numpy as np

# ---------------------------------------------------------------- 自己
SELF_LO = (5, 100, 100)
SELF_HI = (32, 255, 255)
# 2026-12-13 修：自己的图标大小是固定的（不随地图缩放），实测约 1618;
# 「请前往打卡点」下的手指图标是 4142，面积是它的 2.5 倍，
# 原评分 score=area*white 会让手指胜出。把上限压到 3000 直接排除手指。
SELF_AREA = (700, 3000)
SELF_SIDE = (30, 180)
SELF_AR = (0.55, 1.40)
SELF_WHITE = 0.34          # 环形白色阈值（改环形采样后提高）
SELF_XMIN = 0.18
SELF_YMIN, SELF_YMAX = 0.05, 0.78

# ---------------------------------------------------------------- 打卡点
RED1 = ((0, 90, 90), (12, 255, 255))
RED2 = ((168, 90, 90), (180, 255, 255))
CP_AREA = (2000, 15000)
CP_R = (30, 80)
CP_CIRC = 0.62

# ---------------------------------------------------------------- 绿勾
GREEN = ((35, 90, 90), (95, 255, 255))
GC_AREA_MIN = 1500
GC_AR = (0.70, 1.45)
GC_X = (0.20, 0.95)
GC_Y = (0.12, 0.72)

# ---------------------------------------------------------------- 围栏
BLUE = ((85, 110, 150), (110, 255, 255))
BLUE_MIN_PIX = 300

# ---------------------------------------------------------------- 人脸按钮
FACE_BTN_LO = (5, 110, 140)
FACE_BTN_HI = (34, 255, 255)
FACE_BTN_AREA = 8000
FACE_BTN_AR = (1.5, 8.0)


def _hsv(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2HSV)


def _ring_white(img, cx, cy, half):
    """外圈白色占比 —— 用来区分「自己」和「橙色手指图标」

    2026-12-13 事故：原版统计的是**方形区域**的白色占比，
    「请前往打卡点」下面那个手指图标（橙色皮肤 + 浅色地图）完全符合，
    于是 find_self 锁定了这个**固定 UI 图标** → 自己坐标永远不变
    → 方向永远朝同一个死方向 → 一路冲出围栏。

    真正的自己 = 橙色水滴 + 外面一圈**白色半透明圆环**。
    所以只统计**外圈**（半径 > 28% 的那一圈），中心区域不参与。
    手指图标没有这圈白色，会被排除。
    """
    h, w = img.shape[:2]
    x0 = max(0, int(cx - half))
    y0 = max(0, int(cy - half))
    x1 = min(w, int(cx + half))
    y1 = min(h, int(cy + half))
    roi = img[y0:y1, x0:x1]
    if roi.size == 0:
        return 0.0
    hsv = _hsv(roi)
    S, V = hsv[:, :, 1], hsv[:, :, 2]
    white = ((S < 55) & (V > 215))
    rh, rw = white.shape[:2]
    yy, xx = np.ogrid[:rh, :rw]
    rad = np.sqrt((yy - rh / 2.0) ** 2 + (xx - rw / 2.0) ** 2)
    outer = rad > (min(rh, rw) * 0.28)
    if outer.sum() == 0:
        return 0.0
    return float(white[outer].mean())


# ---------------------------------------------------------------- 自己
def find_self(img):
    """返回 (x, y) 或 None"""
    if img is None or getattr(img, 'size', 0) == 0:
        return None
    h, w = img.shape[:2]
    hsv = _hsv(img)
    m = cv2.inRange(hsv, np.array(SELF_LO), np.array(SELF_HI))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    n, _, st, ce = cv2.connectedComponentsWithStats(m, 8)

    best = None
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if not (SELF_AREA[0] <= area <= SELF_AREA[1]):
            continue
        if not (SELF_SIDE[0] <= bw <= SELF_SIDE[1] and
                SELF_SIDE[0] <= bh <= SELF_SIDE[1]):
            continue
        ar = bw / float(bh) if bh else 0.0
        if not (SELF_AR[0] <= ar <= SELF_AR[1]):
            continue
        cx, cy = float(ce[i][0]), float(ce[i][1])
        if cx < w * SELF_XMIN:
            continue
        if not (h * SELF_YMIN <= cy <= h * SELF_YMAX):
            continue
        white = _ring_white(img, cx, cy, max(bw, bh) * 1.15)
        if white < SELF_WHITE:
            continue
        score = area * white
        if best is None or score > best[0]:
            best = (score, cx, cy)
    return (best[1], best[2]) if best else None


# ---------------------------------------------------------------- 红色
def _red_mask(img):
    hsv = _hsv(img)
    m = cv2.bitwise_or(
        cv2.inRange(hsv, np.array(RED1[0]), np.array(RED1[1])),
        cv2.inRange(hsv, np.array(RED2[0]), np.array(RED2[1])))
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))


def find_cps(img):
    """红色打卡点 [(x, y, r)]，已排除气泡/手指/大弹窗"""
    if img is None or getattr(img, 'size', 0) == 0:
        return []
    m = _red_mask(img)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        area = cv2.contourArea(c)
        if not (CP_AREA[0] <= area <= CP_AREA[1]):
            continue
        (x, y), r = cv2.minEnclosingCircle(c)
        if not (CP_R[0] <= r <= CP_R[1]):
            continue
        circ = area / (np.pi * r * r + 1e-6)
        if circ < CP_CIRC:
            continue
        out.append((float(x), float(y), float(r)))
    return out


def nearest_cp(img, me=None):
    """离自己最近的打卡点 (x, y, r, dist_px)，没有返回 None"""
    cps = find_cps(img)
    if not cps:
        return None
    if me is None:
        me = find_self(img)
    if me is None:
        return None
    best = None
    for x, y, r in cps:
        d = ((x - me[0]) ** 2 + (y - me[1]) ** 2) ** 0.5
        if best is None or d < best[3]:
            best = (x, y, r, d)
    return best


def find_green_checks(img):
    """绿勾 [(x, y, area)]"""
    if img is None:
        return []
    hh, ww = img.shape[:2]
    hsv = _hsv(img)
    m = cv2.inRange(hsv, np.array(GREEN[0]), np.array(GREEN[1]))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    n, _, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if area < GC_AREA_MIN:
            continue
        ar = bw / float(bh) if bh else 0.0
        if not (GC_AR[0] <= ar <= GC_AR[1]):
            continue
        cx, cy = float(ce[i][0]), float(ce[i][1])
        if not (ww * GC_X[0] <= cx <= ww * GC_X[1]):
            continue
        if not (hh * GC_Y[0] <= cy <= hh * GC_Y[1]):
            continue
        out.append((cx, cy, int(area)))
    return out


def find_bubble(img):
    """「请前往打卡点」气泡 (cx, cy, tail_dx, tail_dy)，没有返回 None

    气泡宽扁 ar 1.75~3.6，尾巴尖角指向目标。
    """
    if img is None:
        return None
    m = _red_mask(img)
    n, _, st, ce = cv2.connectedComponentsWithStats(m, 8)
    best = None
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if bw < 120 or area < 3000:
            continue
        ar = bw / float(bh) if bh else 0.0
        if ar < 1.75:
            continue
        if best is None or area > best[0]:
            best = (area, x, y, bw, bh, float(ce[i][0]), float(ce[i][1]))
    if best is None:
        return None
    area, x, y, bw, bh, cx, cy = best
    sub = m[y:y + bh, x:x + bw]
    ys, xs = np.nonzero(sub)
    if len(ys) == 0:
        return (cx, cy, 0.0, 1.0)
    ymax = ys.max()
    tip = xs[ys >= ymax - max(2, bh // 12)]
    tipx = float(tip.mean()) + x
    dx = (tipx - cx) / max(1.0, bh)
    dy = 1.0
    norm = (dx * dx + dy * dy) ** 0.5
    return (cx, cy, dx / norm, dy / norm)


# ---------------------------------------------------------------- 围栏
def find_fence(img, me=None):
    """返回 dict(found, margin_px, inward=(east,north), bbox)"""
    miss = {'found': False, 'margin_px': -1.0, 'inward': (0.0, 1.0), 'bbox': None}
    if img is None or getattr(img, 'size', 0) == 0:
        return miss
    hsv = _hsv(img)
    m = cv2.inRange(hsv, np.array(BLUE[0]), np.array(BLUE[1]))
    if int((m > 0).sum()) < BLUE_MIN_PIX:
        return miss
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))

    ys, xs = np.nonzero(m)
    if len(xs) == 0:
        return miss
    bbox = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()))

    if me is None:
        me = find_self(img)
    if me is None:
        return {'found': True, 'margin_px': -1.0, 'inward': (0.0, 1.0), 'bbox': bbox}

    inv = cv2.bitwise_not(m)
    dist = cv2.distanceTransform(inv, cv2.DIST_L2, 5)
    h, w = dist.shape
    px = max(0, min(w - 1, int(me[0])))
    py = max(0, min(h - 1, int(me[1])))
    margin = float(dist[py, px])

    gx = cv2.Sobel(dist, cv2.CV_32F, 1, 0, ksize=5)
    gy = cv2.Sobel(dist, cv2.CV_32F, 0, 1, ksize=5)
    r = 8
    x0, x1 = max(0, px - r), min(w, px + r + 1)
    y0, y1 = max(0, py - r), min(h, py + r + 1)
    ex = float(gx[y0:y1, x0:x1].mean())
    ey = float(gy[y0:y1, x0:x1].mean())
    norm = (ex * ex + ey * ey) ** 0.5
    if norm < 1e-6:
        inward = (0.0, 1.0)
    else:
        inward = (ex / norm, -ey / norm)     # 屏幕 y 向下，北 = -y
    return {'found': True, 'margin_px': margin, 'inward': inward, 'bbox': bbox}


# ---------------------------------------------------------------- 人脸按钮
def face_button(img):
    """人脸弹窗里「暂停跑步并抽查」按钮 (x, y)，没有返回 None

    橙底白字、实心、很宽很扁。跑步页的暂停按钮是正圆(ar≈1.0)，
    被 FACE_BTN_AR 下限 1.5 排除。
    """
    if img is None or getattr(img, 'size', 0) == 0:
        return None
    hsv = _hsv(img)
    m = cv2.inRange(hsv, np.array(FACE_BTN_LO), np.array(FACE_BTN_HI))
    h, w = img.shape[:2]
    m[:int(h * 0.45), :] = 0
    m[int(h * 0.85):, :] = 0
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    n, _, st, ce = cv2.connectedComponentsWithStats(m, 8)
    best = None
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if area < FACE_BTN_AREA:
            continue
        ar = bw / float(bh) if bh else 0.0
        if not (FACE_BTN_AR[0] <= ar <= FACE_BTN_AR[1]):
            continue
        if best is None or area > best[0]:
            best = (area, float(ce[i][0]), float(ce[i][1]))
    return (best[1], best[2]) if best else None


# ---------------------------------------------------------------- 系统权限弹窗
def perm_allow_button(img):
    """MIUI 相机权限弹窗里的蓝色大按钮「仅在使用中允许」中心 (x, y)，没有返回 None。

    2026-12-15 实测：人脸校验第一次拉起相机时弹系统权限页
    （权限说明 -> 拍摄照片和录制视频 -> 拒绝 / 本次运行允许 / 仅在使用中允许）。
    特征：屏幕下半部一个几乎通栏的蓝色圆角按钮（RGB≈13,132,255）。
    """
    if img is None or getattr(img, 'size', 0) == 0:
        return None
    h, w = img.shape[:2]
    y0 = int(h * 0.70)
    roi = img[y0:int(h * 0.96), :]
    b = roi[:, :, 0].astype(int)
    g = roi[:, :, 1].astype(int)
    r = roi[:, :, 2].astype(int)
    m = ((b > 200) & (r < 90) & (g > 90) & (g < 200)).astype(np.uint8) * 255
    n, _, st, ce = cv2.connectedComponentsWithStats(m, 8)
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if area < 20000:
            continue
        if bw > 0.5 * w and bh > 0 and bw / float(bh) > 2.0:
            return (float(ce[i][0]), float(ce[i][1] + y0))
    return None


# ---------------------------------------------------------------- 人脸校验徽章
_BADGE_TPL = [None]


def _badge_tpl():
    if _BADGE_TPL[0] is None:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates', 'face_badge.png')
        arr = np.fromfile(p, dtype=np.uint8)
        _BADGE_TPL[0] = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    return _BADGE_TPL[0]


def face_badge(img, thresh=0.80):
    """地图上的「人脸校验」徽章（圆角方形 pin，白框内有取景框+勾）：
        绿色 = 已通过，黄色 = 未通过，None = 画面里没找到。
    模板：templates/face_badge.png（2026-12-15 ckt 截图裁的绿徽章；灰度匹配，
    颜色在匹配区里再判，黄色版也能命中）。
    """
    if img is None or getattr(img, 'size', 0) == 0:
        return None
    tpl = _badge_tpl()
    if tpl is None:
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    res = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(res)
    if mx < thresh:
        return None
    x, y = loc
    h, w = tpl.shape[:2]
    roi = img[y + 22:y + h - 25, x + 20:x + w - 20]
    if roi.size == 0:
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    sel = hsv[:, :, 1] > 80
    if int(sel.sum()) < 150:
        return None
    hs = hsv[:, :, 0][sel]
    green = int(((hs >= 45) & (hs <= 95)).sum())
    yellow = int(((hs >= 15) & (hs < 45)).sum())
    if green == 0 and yellow == 0:
        return None
    return 'green' if green >= yellow else 'yellow'


# ---------------------------------------------------------------- 首次跑步指引
def guide_button(img):
    """「跑步指引」首次引导弹窗里的黑色胶囊按钮（下一步/我知道了）中心 (x, y)。

    2026-12-15 lcy 新号首跑实测：pm clear 后首次进 SunshineRun 弹 1/3→2/3→3/3
    引导，挡住地图（uiautomator dump 还会报 could not get idle state）。
    特征：下半屏纯黑胶囊 248×99 @1080×2340，上方是青色标题横幅（H≈92-94）。
    返回 None 表示画面里没有。
    """
    if img is None or getattr(img, 'size', 0) == 0:
        return None
    h0, w0 = img.shape[:2]
    b = img[:, :, 0].astype(int)
    g = img[:, :, 1].astype(int)
    r = img[:, :, 2].astype(int)
    dark = ((r < 70) & (g < 70) & (b < 80)).astype(np.uint8)
    n, _, st, ce = cv2.connectedComponentsWithStats(dark, 8)
    for i in range(1, n):
        x, y, w, h, area = st[i]
        if not (150 <= w <= 520 and 50 <= h <= 160):
            continue
        if area < 5000 or area / float(w * h) < 0.45:
            continue
        y0 = max(0, y - 650); y1 = y
        reg = img[y0:y1, :]
        if reg.size == 0:
            continue
        hsv = cv2.cvtColor(reg, cv2.COLOR_BGR2HSV)
        cyan = ((hsv[:, :, 0] >= 80) & (hsv[:, :, 0] <= 110)
                & (hsv[:, :, 1] > 120) & (hsv[:, :, 2] > 150)).mean()
        if cyan < 0.05:
            continue
        return (float(ce[i][0]), float(ce[i][1]))
    return None


# ---------------------------------------------------------------- 弹窗分类
def detect_alert(img, roi=(0.10, 0.90, 0.28, 0.80)):
    """返回 'none' / 'red' / 'face' / 'dialog'

    顺序：红 -> 人脸按钮 -> 白卡 -> 无
    """
    if img is None or getattr(img, 'size', 0) == 0:
        return 'none'
    h, w = img.shape[:2]
    x1, x2 = int(w * roi[0]), int(w * roi[1])
    y1, y2 = int(h * roi[2]), int(h * roi[3])
    sub = img[y1:y2, x1:x2]
    if sub.size == 0:
        return 'none'

    hsv = _hsv(sub)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    red = (((H <= 12) | (H >= 168)) & (S > 150) & (V > 150))
    if float(red.mean()) > 0.22:
        return 'red'

    # face 只认那个橙色宽扁按钮
    if face_button(img) is not None:
        return 'face'

    wr = float(((S < 40) & (V > 225)).mean())

    # dialog 必须是**居中的白卡**。
    #
    # 只看整体白占比会把跑步页判成 dialog：跑步页底部有白底的里程/时间面板，
    # 左侧还有一圈白色按钮栏，整体白占比落在 0.33~0.85 区间，
    # 于是 runloop 每帧都去"清弹窗"，空转到几十轮，一公里都没跑。
    #
    # 真弹窗的白是居中的一块卡，中心区域白得发亮；跑步页中心是地图（浅蓝），
    # 所以再加一道「中心白占比」的门槛。
    ch, cw = sub.shape[:2]
    cs = sub[int(ch * 0.25):int(ch * 0.75), int(cw * 0.20):int(cw * 0.80)]
    if cs.size > 0:
        hc = _hsv(cs)
        wr_center = float(((hc[:, :, 1] < 40) & (hc[:, :, 2] > 225)).mean())
    else:
        wr_center = 0.0

    if 0.33 < wr < 0.85 and wr_center > 0.45:
        return 'dialog'
    return 'none'


def summary(img):
    me = find_self(img)
    cps = find_cps(img)
    gc = find_green_checks(img)
    fe = find_fence(img, me)
    return {
        'self': (round(me[0]), round(me[1])) if me else None,
        'cps': [(round(x), round(y)) for x, y, r in cps],
        'green': len(gc),
        'fence': round(fe['margin_px'], 1) if fe['found'] else None,
        'alert': detect_alert(img),
        'face_btn': face_button(img),
    }
