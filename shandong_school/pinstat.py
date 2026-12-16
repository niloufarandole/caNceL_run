# -*- coding: utf-8 -*-
"""pinstat -- 打卡点检测：给出「每个点的位置 + 红/绿状态」

为什么重写
----------
原有两套检测器都不可靠：
  · find_cps            能定位，但分不清已打卡的点
  · find_green_checks   误报率 67%（把红针、红色横幅、地图绿字都算绿勾）

新做法：按"点"为单位
  1. 红/绿掩码分别取连通域，用面积、圆形度、填充率、白勾占比筛形状
  2. 相近位置（<45px）合并成一个候选
  3. 候选中心 52px 圆内比较红/绿像素，谁多判谁

实测标定（2026-12-10）
    红针      面积 3000~20000，半径约 49
    绿勾徽标  面积 900~4200，47x52，circ 0.84 / fill 0.68 / 白 0.36
    地图绿字  50x48，circ 0.63 / fill 0.53 / 白 0.17  -> 被下面三条卡掉
"""
import math

import cv2
import numpy as np

AREA_RED = (2800, 22000)
AREA_GREEN = (900, 4200)

CIRC_MIN_GREEN = 0.75
FILL_MIN_GREEN = 0.60
WHITE_MIN_GREEN = 0.25

CIRC_MIN_RED = 0.45
ASPECT_RED = (0.62, 1.62)

MERGE_PX = 45
STATE_R = 52

# 只在真正的地图区域找：左侧 240px 是工具栏，顶部 400px 是条件栏/配速卡，
# 底部 1720px 以下是里程栏
VIEW = (240, 400, 1072, 2060)   # 2026-12-16：底边 1720 会把靠下的打卡点裁掉（实测 y=1765 的红针检出 0）


def _mask_red(hsv):
    """只取「真正的红」。

    2026-12-13 修复：原来上限开到 H=10 / 下限 168，
    自己的橙色水滴（H≈8~20 会跨过 10 这条线）被误判成红针，
    导致 do_checkin 一路追自己、锁定距离恒定 124px、原地打转出围栏。
    现在收紧到 H<=6 与 H>=174，并且提高饱和度下限以排除浅色 UI。
    """
    m1 = cv2.inRange(hsv, (0, 165, 90), (6, 255, 255))
    m2 = cv2.inRange(hsv, (174, 165, 90), (180, 255, 255))
    return cv2.bitwise_or(m1, m2)


def _mask_green(hsv):
    return cv2.inRange(hsv, (128, 105, 80), (165, 255, 255))


def _clean(mask):
    m = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    return cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))


def _in_view(x, y):
    return VIEW[0] <= x <= VIEW[2] and VIEW[1] <= y <= VIEW[3]


def _in_view_green(x, y):
    """（保留但当前不用）放宽左边界会引入 27 张误报，
    所以绿色候选仍走 _in_view。已知限制：贴左边缘的绿勾识别不到。"""
    return 0 <= x <= VIEW[2] and VIEW[1] <= y <= VIEW[3]


def _red_candidates(img, mask):
    m = _clean(mask)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        a = cv2.contourArea(c)
        if a < AREA_RED[0] or a > AREA_RED[1]:
            continue
        x, y, w, h = cv2.boundingRect(c)
        if h <= 0:
            continue
        asp = w / float(h)
        if asp < ASPECT_RED[0] or asp > ASPECT_RED[1]:
            continue
        per = cv2.arcLength(c, True)
        if per <= 0:
            continue
        circ = 4.0 * math.pi * a / (per * per)
        if circ < CIRC_MIN_RED:
            continue
        M = cv2.moments(c)
        if M['m00'] <= 0:
            continue
        cx, cy = M['m10'] / M['m00'], M['m01'] / M['m00']
        if not _in_view(cx, cy):
            continue
        out.append((cx, cy, a))
    return out


def _green_candidates(img, mask):
    m = _clean(mask)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    H, W = img.shape[:2]
    out = []
    for c in cnts:
        a = cv2.contourArea(c)
        if a < AREA_GREEN[0] or a > AREA_GREEN[1]:
            continue
        x, y, w, h = cv2.boundingRect(c)
        if w <= 0 or h <= 0:
            continue
        per = cv2.arcLength(c, True)
        if per <= 0:
            continue
        circ = 4.0 * math.pi * a / (per * per)
        if circ < CIRC_MIN_GREEN:
            continue
        fill = a / float(w * h)
        if fill < FILL_MIN_GREEN:
            continue
        cx, cy = x + w / 2.0, y + h / 2.0
        if not _in_view(cx, cy):
            continue
        # 中心近白像素占比（绿勾徽标里的白色对勾）
        r = max(8, int(min(w, h) * 0.35))
        x0, x1 = max(0, int(cx - r)), min(W, int(cx + r))
        y0, y1 = max(0, int(cy - r)), min(H, int(cy + r))
        if x1 <= x0 or y1 <= y0:
            continue
        roi = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
        white = float(((roi[:, :, 2] > 195) & (roi[:, :, 1] < 45)).mean())
        if white < WHITE_MIN_GREEN:
            continue
        out.append((cx, cy, a))
    return out


def pin_state(img, verbose=False):
    if img is None:
        return []
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mr = _mask_red(hsv)
    mg = _mask_green(hsv)

    cands = _red_candidates(img, mr) + _green_candidates(img, mg)

    merged = []
    for (x, y, a) in cands:
        hit = None
        for i, m in enumerate(merged):
            if math.hypot(m[0] - x, m[1] - y) < MERGE_PX:
                hit = i
                break
        if hit is None:
            merged.append([x, y, a])
        else:
            if a > merged[hit][2]:
                merged[hit][0], merged[hit][1], merged[hit][2] = x, y, a

    H, W = img.shape[:2]
    out = []
    for (x, y, a) in merged:
        x0, x1 = max(0, int(x - STATE_R)), min(W, int(x + STATE_R))
        y0, y1 = max(0, int(y - STATE_R)), min(H, int(y + STATE_R))
        if x1 <= x0 or y1 <= y0:
            continue
        red_n = int(mr[y0:y1, x0:x1].sum() / 255)
        grn_n = int(mg[y0:y1, x0:x1].sum() / 255)
        state = 'red' if red_n >= grn_n else 'green'
        out.append({'x': int(x), 'y': int(y), 'state': state,
                    'area': int(a), 'red': red_n, 'green': grn_n})
        if verbose:
            print('   点(%d,%d) %s red=%d green=%d' % (x, y, state, red_n, grn_n))

    out.sort(key=lambda d: (d['y'], d['x']))
    return out


def counts(img):
    st = pin_state(img)
    return (sum(1 for s in st if s['state'] == 'red'),
            sum(1 for s in st if s['state'] == 'green'), st)
