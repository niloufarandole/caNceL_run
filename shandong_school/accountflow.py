# -*- coding: utf-8 -*-
"""accountflow -- UI 节点与页面识别（REBUILT）

原文件在 2026-12-12 整理时被误归档删除。
按全项目调用点重建，接口只需：
    AF.nodes(d)                -> [ {text, desc, cls, clickable, bounds, center}, ... ]
    AF.act_of(d)               -> '包名/Activity'
    AF.find_node(ns, text=...) -> 节点 or None
"""
import re
import xml.etree.ElementTree as ET

_BOUNDS_RE = re.compile(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]')


def act_of(d):
    """当前前台 Activity，形如 com.pkg/.ui.XxxActivity"""
    try:
        out = d.shell('dumpsys activity activities | grep mResumedActivity')
        m = re.search(r'([A-Za-z0-9_.]+/[A-Za-z0-9_.$]+)', out or '')
        return m.group(1) if m else ''
    except Exception:
        return ''


def nodes(d, timeout=25):
    """用 uiautomator dump 取节点树"""
    remote = '/sdcard/_af_dump.xml'
    try:
        d.shell('rm -f %s' % remote, su=True)
        d.shell('uiautomator dump %s' % remote, timeout=timeout)
        xml = d.shell('cat %s' % remote, su=True, timeout=timeout)
    except Exception:
        return []
    i = xml.find('<?xml')
    if i < 0:
        return []
    try:
        root = ET.fromstring(xml[i:])
    except Exception:
        return []

    out = []
    for idx, n in enumerate(root.iter('node')):
        a = n.attrib
        box = (0, 0, 0, 0)
        m = _BOUNDS_RE.match(a.get('bounds', ''))
        if m:
            box = tuple(int(x) for x in m.groups())
        cx = (box[0] + box[2]) // 2
        cy = (box[1] + box[3]) // 2
        text = a.get('text', '')
        desc = a.get('content-desc', '')
        cls = a.get('class', '')
        out.append({
            'text': text,
            'desc': desc,
            'cls': cls,
            'clickable': a.get('clickable') == 'true',
            'bounds': box,
            'center': (cx, cy),
            'cx': cx,          # nav.py / oneclick.py 用这两个
            'cy': cy,
            'PATH': '%s|%s|%s|%d' % (cls, text, desc, idx),   # 唯一标识
            'index': idx,
        })
    return out


def find_node(ns, text=None, desc=None, cls=None):
    """按文本/描述/类名找第一个匹配节点"""
    for n in ns or []:
        if text is not None and text not in (n.get('text') or ''):
            continue
        if desc is not None and desc not in (n.get('desc') or ''):
            continue
        if cls is not None and cls not in (n.get('cls') or ''):
            continue
        return n
    return None


def find_all(ns, text=None, desc=None):
    out = []
    for n in ns or []:
        if text is not None and text not in (n.get('text') or ''):
            continue
        if desc is not None and desc not in (n.get('desc') or ''):
            continue
        out.append(n)
    return out


if __name__ == '__main__':
    import adev
    d = adev.Device()
    print('act:', act_of(d))
    ns = nodes(d)
    print('nodes:', len(ns))
    for n in ns[:10]:
        if n['text'] or n['desc']:
            print('  ', repr(n['text'] or n['desc']), n['center'], 'clickable=' + str(n['clickable']))
