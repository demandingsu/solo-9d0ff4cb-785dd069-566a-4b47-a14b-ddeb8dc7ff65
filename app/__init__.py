"""Flask 应用工厂与路由。"""
from __future__ import annotations

import os

from flask import (Flask, flash, redirect, render_template, request, url_for,
                   jsonify)

from . import services
from .db import get_db, init_app


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret")
    app.config["DB_PATH"] = os.environ.get("SCORE_DB", "/data/score.db")
    if test_config:
        app.config.update(test_config)

    init_app(app)

    def parse_lines(text: str, width: int) -> list[list[int]]:
        """按行解析逗号/空白分隔的整数，每行必须恰好 width 个。"""
        rows: list[list[int]] = []
        for lineno, raw in enumerate(text.splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p for p in line.replace(",", " ").split() if p]
            try:
                nums = [int(p) for p in parts]
            except ValueError as exc:
                raise services.ValidationError(f"第 {lineno} 行含有非整数：{line}") from exc
            if len(nums) != width:
                raise services.ValidationError(
                    f"第 {lineno} 行应有 {width} 个数字，实际 {len(nums)} 个：{line}"
                )
            rows.append(nums)
        return rows

    # ------------------------------------------------------------ 页面

    @app.route("/")
    def index():
        db = get_db()
        # type=int：缺省或非法值都得到 None，即从最新一批开始翻
        before_seq = request.args.get("before", type=int)
        page = services.list_errata_batches_page(db, before_seq)
        return render_template(
            "index.html",
            notes=services.list_notes(db),
            issues=services.list_issues(db),
            batches=page["batches"],
            has_older=page["has_older"],
            next_before_seq=page["next_before_seq"],
        )

    @app.route("/notes", methods=["POST"])
    def add_notes():
        db = get_db()
        bulk = request.form.get("bulk_notes", "").strip()
        try:
            if bulk:
                rows = parse_lines(bulk, 2)
            else:
                rows = [[int(request.form["note_no"]),
                         int(request.form["real_pitch"])]]
            changed = 0
            for note_no, pitch in rows:
                if not 0 <= pitch <= 127:
                    raise services.ValidationError(f"音符 {note_no} 的实音 {pitch} 超出 0-127")
                if services.upsert_note(db, note_no, pitch):
                    changed += 1
            db.commit()
            flash(f"已保存 {len(rows)} 个音符（实际变化 {changed} 个）", "ok")
        except (services.ValidationError, KeyError, ValueError) as exc:
            db.rollback()
            flash(f"录入失败：{exc}", "err")
        return redirect(url_for("index"))

    @app.route("/issues", methods=["POST"])
    def create_issue():
        db = get_db()
        try:
            label = request.form["label"].strip() or "未命名分谱"
            shift = int(request.form["shift"])
            direction = request.form.get("direction", "higher")
            if direction == "lower":
                shift = -abs(shift)
            else:
                shift = abs(shift)
            if not services.list_notes(db):
                raise services.ValidationError("总谱还没有任何音符，无法发谱")
            version = services.issue_part(db, label, shift)
            db.commit()
            flash(f"已发出第 {version} 版分谱《{label}》，半音差 shift={shift}", "ok")
            return redirect(url_for("view_part", version=version))
        except (services.ValidationError, KeyError, ValueError) as exc:
            db.rollback()
            flash(f"发谱失败：{exc}", "err")
            return redirect(url_for("index"))

    @app.route("/parts/<int:version>")
    def view_part(version: int):
        db = get_db()
        issue = services.get_issue(db, version)
        if issue is None:
            flash(f"版号 {version} 不存在", "err")
            return redirect(url_for("index"))
        return render_template(
            "part.html", issue=issue, rows=services.get_snapshot(db, version)
        )

    @app.route("/errata", methods=["POST"])
    def submit_errata():
        db = get_db()
        try:
            rows = parse_lines(request.form["errata_text"], 3)
            entries = [
                {"version": v, "note_no": n, "new_notated_pitch": p}
                for v, n, p in rows
            ]
            result = services.process_errata(db, entries)
        except services.ValidationError as exc:
            db.rollback()
            flash(f"勘误处理失败：{exc}", "err")
            return redirect(url_for("index"))
        return redirect(url_for("view_batch", batch_id=result["batch_id"]))

    @app.route("/errata/<batch_id>")
    def view_batch(batch_id: str):
        db = get_db()
        rows = services.get_batch(db, batch_id)
        if not rows:
            flash(f"批次 {batch_id} 不存在", "err")
            return redirect(url_for("index"))
        # 只查这一批的摘要，不再为定位单批而聚合全库 errata
        batch = services.get_batch_summary(db, batch_id)
        return render_template("batch.html", batch=batch, rows=rows)

    # ------------------------------------------------------- JSON API

    @app.get("/api/notes")
    def api_notes():
        db = get_db()
        return jsonify([dict(r) for r in services.list_notes(db)])

    @app.post("/api/notes")
    def api_upsert_notes():
        db = get_db()
        payload = request.get_json(force=True)
        items = payload if isinstance(payload, list) else [payload]
        changed = 0
        for it in items:
            note_no, pitch = int(it["note_no"]), int(it["real_pitch"])
            if not 0 <= pitch <= 127:
                return jsonify({"error": f"pitch {pitch} out of range"}), 400
            if services.upsert_note(db, note_no, pitch):
                changed += 1
        db.commit()
        return jsonify({"saved": len(items), "changed": changed})

    @app.post("/api/issues")
    def api_issue():
        db = get_db()
        data = request.get_json(force=True)
        shift = int(data["shift"])
        version = services.issue_part(
            db, str(data.get("label") or "未命名分谱"), shift
        )
        db.commit()
        return jsonify({"version": version, "shift": shift})

    @app.get("/api/parts/<int:version>")
    def api_part(version: int):
        db = get_db()
        if services.get_issue(db, version) is None:
            return jsonify({"error": "version not found"}), 404
        return jsonify([dict(r) for r in services.get_snapshot(db, version)])

    @app.post("/api/errata")
    def api_errata():
        db = get_db()
        entries = request.get_json(force=True)
        try:
            result = services.process_errata(db, entries)
        except services.ValidationError as exc:
            db.rollback()
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.get("/api/errata/<batch_id>")
    def api_batch(batch_id: str):
        db = get_db()
        rows = services.get_batch(db, batch_id)
        if not rows:
            return jsonify({"error": "batch not found"}), 404
        return jsonify([dict(r) for r in rows])

    return app
