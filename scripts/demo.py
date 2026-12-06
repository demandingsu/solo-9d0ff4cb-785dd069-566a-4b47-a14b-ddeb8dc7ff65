"""命令行演示：通过运行中的网页 API 走完「发谱 → 跨调勘误 → 冲突保留」全流程。

用法：
  1. 先启动服务： SCORE_DB=./data/demo.db python wsgi.py
  2. 另开终端：   python scripts/demo.py
仅用标准库，容器内外都能跑。
"""
import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"


def call(method: str, path: str, payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode()
            return json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        print(f"  !! HTTP {exc.code}: {exc.read().decode()}")
        raise


def show(title, value):
    print(f"\n=== {title} ===")
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main():
    print("① 录入一个声部的总谱实音（音符编号 → MIDI 实音）")
    call("POST", "/api/notes", [
        {"note_no": 1, "real_pitch": 60},   # C4
        {"note_no": 2, "real_pitch": 62},   # D4
        {"note_no": 3, "real_pitch": 64},   # E4
        {"note_no": 4, "real_pitch": 65},   # F4
    ])
    show("当前总谱", call("GET", "/api/notes"))

    print("\n② 发两份不同移调的分谱")
    v1 = call("POST", "/api/issues", {"label": "降B单簧管", "shift": 2})   # 记谱高2
    v2 = call("POST", "/api/issues", {"label": "F圆号", "shift": -5})      # 记谱低5
    show(f"版{v1['version']} 降B单簧管快照（记谱=实音+2）",
         call("GET", f"/api/parts/{v1['version']}"))
    show(f"版{v2['version']} F圆号快照（记谱=实音-5）",
         call("GET", f"/api/parts/{v2['version']}"))

    print("\n③ 跨调勘误：音符2 实音应改为 70")
    print("   降B分谱(+2)记谱写 72；F圆号分谱(-5)记谱写 65 —— 折回都是 70，应合并一次")
    ok = call("POST", "/api/errata", [
        {"version": 1, "note_no": 2, "new_notated_pitch": 72},
        {"version": 2, "note_no": 2, "new_notated_pitch": 65},
    ])
    show("批次结果（全部合并）", ok)

    print("\n④ 制造冲突：发谱后直接改总谱音符3（64→80），再提交针对音符3的勘误")
    call("POST", "/api/notes", {"note_no": 3, "real_pitch": 80})
    bad = call("POST", "/api/errata", [
        {"version": 1, "note_no": 3, "new_notated_pitch": 70},  # 折回68，但音3已动过
        {"version": 1, "note_no": 4, "new_notated_pitch": 68},  # 折回66，音4没动，正常合并
    ])
    show("批次结果（1 冲突保留现值 + 1 合并）", bad)

    print("\n⑤ 折回不一致的冲突：同一音符1，两谱改法折回不同")
    clash = call("POST", "/api/errata", [
        {"version": 1, "note_no": 1, "new_notated_pitch": 69},  # 折回 67
        {"version": 2, "note_no": 1, "new_notated_pitch": 63},  # 折回 68
    ])
    show("批次结果（全部冲突，音符1 保留现值 60）", clash)

    final = call("GET", "/api/notes")
    show("最终总谱（音1=60 保留，音2=70 合并，音3=80 保留，音4=66 合并）", final)
    print("\n网页查看： http://127.0.0.1:8000/ （旧版分谱 /parts/1、/parts/2 仍为发谱原样）")


if __name__ == "__main__":
    main()
