# -*- coding: utf-8 -*-
"""fence -- 围栏 / 场地参数（按学校切换，唯一来源）

2026-12-14 改为读取 sites.json：
    sites.json 的 active 指向当前场地；CENTER / HALF_E / HALF_N / RA / RB
    都从当前场地取。切换用 switch_site.py <学校>。

历史（衢州学院）：
  2026-12-11 现场标定：围栏约 45m(东西) x 62m(南北)，m/px≈0.0818。
  CENTER 用回原常量（实测 44 秒可打卡）。
"""
import io
import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
SITES_FILE = os.path.join(_HERE, 'sites.json')

_FALLBACK = {
    '衢州学院': {
        'center': [28.984746, 118.866534],
        'half_e': 20.0, 'half_n': 30.0, 'full_w': 45.0, 'full_h': 62.0,
        'ra': 14.0, 'rb': 22.0,
    }
}


def load_sites():
    """返回 (active_name, {name: site})，读不到就用内置回退"""
    try:
        d = json.load(io.open(SITES_FILE, encoding='utf-8'))
        sites = d.get('sites') or {}
        if sites:
            return d.get('active') or next(iter(sites)), sites
    except Exception:
        pass
    return '衢州学院', _FALLBACK


def active_name():
    return load_sites()[0]


def list_sites():
    return load_sites()[1]


def set_active(name):
    """把 active 改成 name（写回 sites.json）"""
    _, sites = load_sites()
    if name not in sites:
        raise SystemExit('没有这个场地: %s（可选: %s）' % (name, ', '.join(sites)))
    d = {'active': name, 'sites': sites}
    io.open(SITES_FILE, 'w', encoding='utf-8', newline='\n').write(
        json.dumps(d, ensure_ascii=False, indent=2) + '\n')
    return sites[name]


def get(name=None):
    an, sites = load_sites()
    return sites.get(name or an) or list(sites.values())[0]


# ---- 模块级常量：import 时按 active 场地加载 ----
ACTIVE = active_name()
_S = get(ACTIVE)
CENTER = tuple(_S['center'])
HALF_E = float(_S.get('half_e', 20.0))
HALF_N = float(_S.get('half_n', 30.0))
FULL_W = float(_S.get('full_w', 45.0))
FULL_H = float(_S.get('full_h', 62.0))
RA = float(_S.get('ra', 14.0))
RB = float(_S.get('rb', 22.0))


def clamp(de, dn):
    """把相对中心的东/北偏移钳在围栏内"""
    if de > HALF_E:
        de = HALF_E
    elif de < -HALF_E:
        de = -HALF_E
    if dn > HALF_N:
        dn = HALF_N
    elif dn < -HALF_N:
        dn = -HALF_N
    return de, dn


if __name__ == '__main__':
    print('active:', ACTIVE, 'center:', CENTER)
    for k, v in list_sites().items():
        print(' ', k, v.get('center'), 'verified=', v.get('verified'))