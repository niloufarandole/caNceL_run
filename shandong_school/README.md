# 闪动校园 (shandong_school) 自动化

Phase-2 版本：不再用模拟器，直接对真机（adb）做「截图识别 → 模拟坐标 → 跑步打卡 / 绕圈」。

## 文件
- `oneclick.py`   主状态机：确认跑步页 → 缩放到能看见打卡点 → 追打卡点（气泡选点）→ 绕圈补里程 / 人脸校验
- `vision.py`     视觉识别：气泡 / 自己的水滴 / 打卡点徽章 / 弹窗按钮 / 人脸校验徽章 / 授权弹窗
- `pinstat.py`    打卡点检测：红/绿独立点 + 状态
- `inject.py`     坐标注入：写 /data/system/lcs_path.txt（LSPosed 模块 lab.lcsloc.inject 读取），单点 goto + 多点轨迹 push
- `adev.py`       设备封装（adb_path / serial / shell / grab / tap）
- `accountflow.py` Activity 判定等
- `fence.py` / `sites.json`  场地中心 / 围栏（半宽高）/ 跑道椭圆参数
- `goto_sunshine.py`  用 root 启动未导出 Activity 直接进跑步页
- `fsm_runner.py`  全流程状态机（切场 → 切号 → 烧脸 → 进场 → 跑 → 校验 → 恢复）
- `templates/`    弹窗标题模板（离开围栏了 / 跑太慢了）与人脸校验徽章模板

## 前置
- 安卓真机 + adb（本代码里写死 `b5536e19`，自行改动）
- LSPosed 模块 `lab.lcsloc.inject`（hook system_server 的 requestLocationUpdates，按包名注入坐标）
- App 已登录并停在「阳光跑」进行中页面；`goto_sunshine.py` 需要 root 启动 Activity

## 用法
```
python goto_sunshine.py            # 进跑步页
python oneclick.py --no-enter      # 跑整单（打卡 → 绕圈）
python fsm_runner.py add ACCOUNT   # 走全流程状态机
```

## 说明
- 原 `caNceL_run` 是模拟器路线（adb 推坐标，App 认不认看运气）；这里是真机路线：LSPosed 注入 + 截图闭环 + 打卡点追点。
- 参数（场地坐标、围栏、速度）都在 `sites.json` / `oneclick.py` 顶部常量里，换场地先改 `sites.json`。
