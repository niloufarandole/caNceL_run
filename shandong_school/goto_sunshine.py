# -*- coding: utf-8 -*-
"""goto_sunshine -- 进阳光跑跑步页（2026-12-13 实机验证通过）

已验证成功的完整路径
====================
    su -c am start CollegeActivity          ← 关键：root 直接启动，完全绕开首页广告
      -> 即刻开练 (220,1046)                 ← 真正的入口，不是「活动跑」
      -> RunIndexActivity「开始跑步」(540,2055)
      -> ReadyActivity：依次处理 3 个弹窗
           ① 跑步成绩说明   -> 不再提示 / 我知道了
           ② 必要权限未开启 -> 暂不开启继续跑步
           ③ 重要提示       -> 暂不开启，继续跑步
      -> SunshineRunActivity

为什么不用首页/活动跑
--------------------
* 首页是 WebView，图标区经常被拼多多/UC 广告盖住，点击会跳到广告。
* 「活动跑」列表（本学期/历史）实测均为「暂无数据」，那不是开单入口。
* 「即刻开练」在 CollegeActivity 里，才是 RunIndex 的入口。

用法
----
    E:\\pylocal\\python.exe goto_sunshine.py          # 一路进到 SunshineRunActivity
    E:\\pylocal\\python.exe goto_sunshine.py --check   # 只检查当前在哪

返回
----
    0 = 已在 SunshineRunActivity
    1 = 失败（会打印停在哪一步）
    2 = 未登录
"""
import os
import subprocess
import sys
import time

PKG = 'com.huachenjie.shandong_school'
ADB = r'C:\k\runbot\scrcpy\scrcpy-win64-v5.0.1\adb.exe'

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import adev                      # noqa: E402
import accountflow as AF         # noqa: E402
from fence import CENTER          # noqa: E402  按 sites.json 的 active 场地


def log(m):
    print('  %s' % m, flush=True)


def act(d):
    return AF.act_of(d)


def root_start(activity):
    """用 root 启动未导出的 Activity（绕过 exported 限制）"""
    cmd = ("su -c 'am start -n %s/%s --user 0'" % (PKG, activity))
    r = subprocess.run([ADB, 'shell', cmd], capture_output=True,
                       text=True, encoding='utf-8', errors='replace')
    out = (r.stdout or '') + (r.stderr or '')
    return 'Error' not in out and 'Exception' not in out


def tap_text(d, labels, wait=3.0):
    """按文字找按钮并点击，返回是否点到"""
    ns = AF.nodes(d)
    for k in labels:
        n = AF.find_node(ns, text=k)
        if n:
            log('   点「%s」(%d,%d)' % (k, n['cx'], n['cy']))
            d.tap(n['cx'], n['cy'])
            time.sleep(wait)
            return True
    return False


def main():
    d = adev.Device()
    a = act(d)

    if '--check' in sys.argv:
        log('当前: %s' % a[-48:])
        return 0 if 'SunshineRun' in a else 1
    if 'SunshineRun' in a:
        log('已在 SunshineRunActivity，无需进场')
        return 0
    if 'Login' in a or 'Welcome' in a:
        log('NEED_LOGIN：需要先登录')
        return 2

    # ---------- 1. root 启动 CollegeActivity（绕开首页广告）----------
    log('1) root 启动 CollegeActivity')
    if not root_start('com.huachenjie.college.page.sport.CollegeActivity'):
        log('   启动失败，回退：尝试从首页点运动')
    time.sleep(5)
    a = act(d)
    log('   -> %s' % a[-44:])

    if 'CollegeActivity' not in a:
        # 回退路径：拉起 App 再点运动图标
        d.shell('monkey -p %s -c android.intent.category.LAUNCHER 1' % PKG)
        time.sleep(9)
        d.tap(146, 851)
        time.sleep(4)
        a = act(d)
        log('   回退后 -> %s' % a[-44:])

    if 'CollegeActivity' not in a:
        log('FAILED: 进不了 CollegeActivity')
        return 1

    # ---------- 2. 即刻开练 ----------
    log('2) 即刻开练 (220,1046)')
    d.tap(220, 1046)
    time.sleep(5)
    a = act(d)
    log('   -> %s' % a[-44:])

    if 'RunIndex' not in a:
        # 2026-12-15 晚版布局：「即刻开练」胶囊上移，旧坐标 (220,1046) 点到卡片下沿
        log('   -> 未进 RunIndex，重试 (215,996)')
        d.tap(215, 996)
        time.sleep(5)
        a = act(d)
        log('   -> %s' % a[-44:])

    if 'RunIndex' not in a:
        log('FAILED: 进不了 RunIndexActivity')
        return 1

    # ---------- 3. 开始跑步 ----------
    # ★ 2026-12-14：上次异常退出会留下「您有未完成的跑步……还有 N 次恢复机会」。
    # 用户既定规则是**永不恢复旧单**，所以这里直接点「结束跑步」，再重新开始。
    # 不处理这个弹窗，就会一直卡在 RunIndex（压测第 4/5 轮就是这么废掉的）。
    log('3) 开始跑步 (540,2055)')
    for attempt in range(3):
        d.tap(540, 2055)
        time.sleep(5)
        a = act(d)
        log('   -> %s' % a[-44:])
        if 'RunIndex' not in a:
            break
        if tap_text(d, ['结束跑步'], 3.0):
            log('   有未完成记录 -> 已点「结束跑步」（不恢复旧单）')
            time.sleep(3)
            continue
        break

    # ---------- 4. Ready 页三个弹窗 ----------
    log('4) 处理 Ready 页弹窗')
    for i in range(6):
        a = act(d)
        if 'SunshineRun' in a:
            break
        if 'Ready' not in a and 'run' not in a.lower():
            break
        # ① 跑步成绩说明
        if tap_text(d, ['不再提示'], 2.0):
            tap_text(d, ['我知道了'], 2.5)
            continue
        # ② 必要权限未开启
        if tap_text(d, ['暂不开启继续跑步'], 2.5):
            continue
        # ③ 重要提示
        if tap_text(d, ['暂不开启，继续跑步'], 2.5):
            continue
        # 围栏相关
        if tap_text(d, ['先不跑了'], 1.5):
            import inject
            inject.goto(d, CENTER[0], CENTER[1], strict=False, verbose=False)
            time.sleep(6)
            continue
        # 没有可点的弹窗了，点 GO 圆心
        log('   [%d] 无弹窗，点 GO (540,2114)' % i)
        d.tap(540, 2114)
        time.sleep(6)

    a = act(d)
    log('最终: %s' % a[-48:])
    ok = 'SunshineRun' in a
    print('READY_TO_RUN' if ok else 'FAILED_TO_RUN', flush=True)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
