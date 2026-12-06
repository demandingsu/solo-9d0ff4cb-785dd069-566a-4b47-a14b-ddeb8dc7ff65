"""HTTP 层测试：表单与 JSON API 走通完整演示流程。"""


def test_full_demo_flow_via_forms(client):
    # 1) 批量录入总谱
    resp = client.post("/notes", data={"bulk_notes": "1, 60\n2, 62\n3, 64\n"})
    assert resp.status_code == 302

    # 2) 发两份不同调的分谱
    r1 = client.post("/issues", data={
        "label": "降B单簧管", "shift": "2", "direction": "higher"})
    assert r1.status_code == 302 and "/parts/1" in r1.headers["Location"]
    r2 = client.post("/issues", data={
        "label": "F圆号", "shift": "5", "direction": "lower"})
    assert "/parts/2" in r2.headers["Location"]

    # 3) 快照数值正确
    p1 = client.get("/parts/1").get_data(as_text=True)
    assert "62" in p1 and "64" in p1 and "66" in p1  # 60+2,62+2,64+2
    p2 = client.get("/parts/2").get_data(as_text=True)
    assert "55" in p2  # 60-5

    # 4) 跨调勘误：音2 目标实音 70 → +2 记谱 72；-5 记谱 65
    resp = client.post("/errata", data={"errata_text": "1, 2, 72\n2, 2, 65\n"})
    assert resp.status_code == 302
    batch_url = resp.headers["Location"]
    page = client.get(batch_url).get_data(as_text=True)
    assert "合并 2" in page and "冲突 0" in page

    # 5) 总谱已写回 70，旧版快照原样
    notes = client.get("/api/notes").get_json()
    assert {n["note_no"]: n["real_pitch"] for n in notes}[2] == 70
    old = client.get("/api/parts/1").get_json()
    note2_snap = next(r for r in old if r["note_no"] == 2)
    assert note2_snap["notated_pitch"] == 64  # 旧版仍是 62+2


def test_conflict_batch_via_api(client):
    client.post("/api/notes", json=[
        {"note_no": 1, "real_pitch": 60},
        {"note_no": 2, "real_pitch": 62},
    ])
    client.post("/api/issues", json={"label": "降B", "shift": 2})
    # 发谱后改动音1
    client.post("/api/notes", json={"note_no": 1, "real_pitch": 80})
    result = client.post("/api/errata", json=[
        {"version": 1, "note_no": 1, "new_notated_pitch": 69},  # 冲突：已动过
        {"version": 1, "note_no": 2, "new_notated_pitch": 66},  # 合并到64
    ]).get_json()
    assert result["conflict_count"] == 1 and result["merged_count"] == 1
    notes = {n["note_no"]: n["real_pitch"] for n in client.get("/api/notes").get_json()}
    assert notes[1] == 80 and notes[2] == 64
    detail = client.get(f"/api/errata/{result['batch_id']}").get_json()
    statuses = {d["note_no"]: d["status"] for d in detail}
    assert statuses == {1: "conflict", 2: "merged"}


def test_bad_input_flashes_error(client):
    resp = client.post("/notes", data={"bulk_notes": "1, 不是数字\n"})
    assert resp.status_code == 302
    page = client.get("/").get_data(as_text=True)
    assert "录入失败" in page


def test_issue_with_empty_score_rejected(client):
    resp = client.post("/issues", data={
        "label": "空", "shift": "1", "direction": "higher"})
    page = client.get("/").get_data(as_text=True)
    assert "总谱还没有任何音符" in page
