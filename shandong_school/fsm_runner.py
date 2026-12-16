# -*- coding: utf-8 -*-
"""fsm_runner.py -- 闪动校园代跑全流程状态机（可断点续跑、可单步调试）

状态:
    IDLE            从队列取下一个账号
    SWITCH_SITE     切 sites.json 的 active 场地
    SWITCH_ACCOUNT  acct_switch.py switch <phone>（重启+启动 App+CHECK_OK）
    FLASH_FACE      把账号本人脸烧到 ESP32-C6（需要人脸校验的学校）
    ENTER_RUN       goto_sunshine.py 进场到 SunshineRunActivity
    RUN             oneclick.py（打卡→绕圈→人脸→达标）
    VERIFY          看日志判定成功/失败
    RECOVER         失败恢复：暂停→等结算→重新跑步→Ready→GO
    RECORD          记录结果
    DONE            队列跑完

用法（在 闪动校园 目录下）:
    E:\pylocal\python.exe fsm_runner.py add ACCOUNT_6126 ACCOUNT_1449
    E:\pylocal\python.exe fsm_runner.py status
    E:\pylocal\python.exe fsm_runner.py step        # 只走一个状态
    E:\pylocal\python.exe fsm_runner.py run         # 一直走到 DONE
    E:\pylocal\python.exe fsm_runner.py reset

状态存 fsm_state.json（可手改），事件日志 logs/fsm_<date>.log
"""
import io
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(ROOT, 'fsm_state.json')
LOG_DIR = os.path.join(ROOT, 'logs', 'fsm')
os.makedirs(LOG_DIR, exist_ok=True)

PY = r'E:\pylocal\python.exe'
PY38 = r'C:\Python38\python.exe'
ESPTOOL = r'C:\Python38\Scripts\esptool.exe'
ADB = r'C:\k\runbot\scrcpy\scrcpy-win64-v5.0.1\adb.exe'
BOARD = r'N:\002智能体交流场所_机械硬盘\智能体工作区\代码相关\个人项目\20261214开发板相关\esp32_c6\tjc4832t035'
PORT = 'COM10'
SERIAL = 'b5536e19'

GEN_MAP = {
    'ACCOUNT_5694': 'gen_face_runs.py',
    'ACCOUNT_6126': 'gen_face_runs_zxh.py',
    'ACCOUNT_8828': 'gen_face_runs_lcy5.py',
}
NO_CHECKIN_SITES = {'南昌理工'}
MAX_ATTEMPTS = 2


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def log(msg):
    line = '[%s] %s' % (now(), msg)
    print(line, flush=True)
    with io.open(os.path.join(LOG_DIR, 'fsm_%s.log' % time.strftime('%Y%m%d')), 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def sh(cmd, timeout=900, cwd=ROOT):
    log('RUN ' + subprocess.list2cmdline(cmd))
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout)
        out = (r.stdout or b'').decode('utf-8', 'replace') + (r.stderr or b'').decode('utf-8', 'replace')
        return r.returncode, out
    except subprocess.TimeoutExpired:
        return -9, 'TIMEOUT'
    except Exception as e:
        return -1, str(e)


def adb(*args, timeout=60):
    try:
        r = subprocess.run([ADB, '-s', SERIAL] + list(args), capture_output=True, timeout=timeout)
        return (r.stdout or b'').decode('utf-8', 'replace')
    except Exception:
        return ''


def load_state():
    if os.path.exists(STATE_FILE):
        return json.load(io.open(STATE_FILE, encoding='utf-8'))
    return {'state': 'IDLE', 'queue': [], 'cur': None, 'current_phone': None,
            'flashed': None, 'attempts': 0, 'result': None, 'run_seq': 0}


def save_state(S):
    with io.open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(S, f, ensure_ascii=False, indent=2)


def accounts():
    return json.load(io.open(os.path.join(ROOT, 'accounts.json'), encoding='utf-8'))['accounts']


def site_of(phone):
    a = accounts().get(phone) or {}
    return a.get('site') or a.get('school') or ''


# ---------------- 状态实现 ----------------
def st_IDLE(S):
    if not S['queue']:
        S['state'] = 'DONE'
        return
    S['cur'] = S['queue'].pop(0)
    S['attempts'] = 0
    S['result'] = None
    log('=== 新任务 %s (%s) ===' % (S['cur'], site_of(S['cur'])))
    S['state'] = 'SWITCH_SITE'


def st_SWITCH_SITE(S):
    site = site_of(S['cur'])
    cur = json.load(io.open(os.path.join(ROOT, 'sites.json'), encoding='utf-8'))['active']
    if site and cur != site:
        rc, out = sh([PY38, 'switch_site.py', site])
        log(out.strip()[-200:])
    S['state'] = 'SWITCH_ACCOUNT'


def st_SWITCH_ACCOUNT(S):
    if S.get('current_phone') != S['cur']:
        rc, out = sh([PY38, 'acct_switch.py', 'switch', S['cur']], timeout=600)
        log(out.strip()[-300:])
        if 'CHECK_OK' in out:
            S['current_phone'] = S['cur']
            S['flashed'] = None
        else:
            log('!! 切号失败')
            S['state'] = 'RECORD'
            return
    S['state'] = 'FLASH_FACE'


def st_FLASH_FACE(S):
    gen = GEN_MAP.get(S['cur'])
    if not gen or S.get('flashed') == S['cur']:
        S['state'] = 'ENTER_RUN'
        return
    code, out = sh([PY38, gen], cwd=BOARD, timeout=300)
    log(out.strip()[-200:])
    code, out = sh([PY38, 'build_local.py'], cwd=BOARD, timeout=600)
    log(out.strip()[-200:])
    code, out = sh([ESPTOOL, '--chip', 'esp32c6', '--port', PORT, '--baud', '115200',
                    'write_flash', '--flash_size', 'keep', '0x10000',
                    os.path.join(BOARD, 'rebuild', 'c6_tjc.bin')], timeout=300)
    log(out.strip()[-200:])
    # 读串口确认 FACE_SENT
    got = False
    try:
        import serial
        s = serial.Serial(PORT, 115200, timeout=0.5)
        t0 = time.time(); buf = b''
        while time.time() - t0 < 60:
            buf += s.read(4096)
            if b'FACE_SENT' in buf:
                got = True; break
        s.close()
    except Exception as e:
        log('serial err %s' % e)
    if got:
        S['flashed'] = S['cur']
        S['state'] = 'ENTER_RUN'
    else:
        log('!! FACE_SENT 未见，重试')
        S['state'] = 'FLASH_FACE'


def st_ENTER_RUN(S):
    rc, out = sh([PY, 'goto_sunshine.py'], timeout=300)
    log(out.strip()[-200:])
    if 'READY_TO_RUN' in out or '已在 SunshineRunActivity' in out:
        S['state'] = 'RUN'
    else:
        S['attempts'] += 1
        S['state'] = 'RECOVER' if S['attempts'] <= MAX_ATTEMPTS else 'RECORD'


def st_RUN(S):
    S['run_seq'] = S.get('run_seq', 0) + 1
    args = [PY, '-u', 'oneclick.py', '--no-enter']
    if site_of(S['cur']) in NO_CHECKIN_SITES:
        args.append('--no-checkin')
    logf = os.path.join(ROOT, 'logs', 'run_%s' % time.strftime('%Y%m%d'),
                        'oneclick_fsm_%s_%d.log' % (S['cur'], S['run_seq']))
    os.makedirs(os.path.dirname(logf), exist_ok=True)
    log('RUN oneclick -> %s' % logf)
    try:
        with io.open(logf, 'w', encoding='utf-8') as f:
            p = subprocess.run(args, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, timeout=2400)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        rc = -9
    txt = io.open(logf, encoding='utf-8', errors='replace').read() if os.path.exists(logf) else ''
    S['last_log'] = logf
    S['result'] = 'success' if '里程达标' in txt else 'fail'
    log('oneclick rc=%s result=%s' % (rc, S['result']))
    S['state'] = 'VERIFY'


def st_VERIFY(S):
    if S.get('result') == 'success':
        S['state'] = 'RECORD'
    else:
        S['attempts'] += 1
        if S['attempts'] <= MAX_ATTEMPTS:
            S['state'] = 'RECOVER'
        else:
            S['state'] = 'RECORD'


def st_RECOVER(S):
    log('RECOVER: 暂停 -> 长按红钮结束 -> 重新跑步 -> GO')
    adb('shell', 'input', 'tap', '540', '1777')
    time.sleep(2)
    # 用户提示：暂停页左侧红圆钮「长按结束跑步」可直接结束，不用等 125s 倒计时
    adb('shell', 'input', 'swipe', '334', '1980', '334', '1980', '1500')
    time.sleep(5)
    adb('shell', 'input', 'tap', '810', '2199')
    time.sleep(5)
    act = adb('shell', 'dumpsys activity activities | grep mResumedActivity')
    if 'ReadyActivity' in act:
        adb('shell', 'input', 'tap', '540', '2114')
        time.sleep(4)
        S['state'] = 'RUN'
    else:
        # 再试一次点失败页按钮；仍不行 -> 重新 ENTER_RUN
        adb('shell', 'input', 'tap', '810', '2199')
        time.sleep(4)
        act = adb('shell', 'dumpsys activity activities | grep mResumedActivity')
        if 'ReadyActivity' in act:
            adb('shell', 'input', 'tap', '540', '2114')
            time.sleep(4)
            S['state'] = 'RUN'
        else:
            S['state'] = 'ENTER_RUN'


def st_RECORD(S):
    rec = os.path.join(ROOT, 'logs', 'fsm_records.csv')
    newf = not os.path.exists(rec)
    with io.open(rec, 'a', encoding='utf-8') as f:
        if newf:
            f.write('time,phone,result,attempts,log\n')
        f.write('%s,%s,%s,%d,%s\n' % (now(), S['cur'], S.get('result'), S['attempts'], S.get('last_log', '')))
    S['attempts'] = 0
    S['state'] = 'IDLE'


HANDLERS = {
    'IDLE': st_IDLE,
    'SWITCH_SITE': st_SWITCH_SITE,
    'SWITCH_ACCOUNT': st_SWITCH_ACCOUNT,
    'FLASH_FACE': st_FLASH_FACE,
    'ENTER_RUN': st_ENTER_RUN,
    'RUN': st_RUN,
    'VERIFY': st_VERIFY,
    'RECOVER': st_RECOVER,
    'RECORD': st_RECORD,
}


def step(S):
    if S['state'] == 'DONE':
        return False
    fn = HANDLERS.get(S['state'])
    if not fn:
        log('未知状态 %s' % S['state']); return False
    log('--- state=%s ---' % S['state'])
    fn(S)
    save_state(S)
    return S['state'] != 'DONE'


def main(argv):
    S = load_state()
    cmd = argv[1] if len(argv) > 1 else 'status'
    if cmd == 'add':
        S['queue'].extend(argv[2:])
        save_state(S); print('queue=', S['queue']); return
    if cmd == 'reset':
        S = {'state': 'IDLE', 'queue': [], 'cur': None, 'current_phone': None,
             'flashed': None, 'attempts': 0, 'result': None, 'run_seq': 0}
        save_state(S); print('reset'); return
    if cmd == 'status':
        print(json.dumps(S, ensure_ascii=False, indent=2)); return
    if cmd == 'step':
        step(S); print('state ->', S['state']); return
    if cmd == 'run':
        n = 0
        while step(S) and n < 200:
            n += 1
        print('done state=', S['state']); return
    print(__doc__)


if __name__ == '__main__':
    main(sys.argv)
