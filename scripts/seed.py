"""向空库播种演示数据，便于直接打开网页查看。

SCORE_DB=./data/demo.db python scripts/seed.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app, services  # noqa: E402

app = create_app()
with app.app_context():
    from app.db import get_db

    db = get_db()
    if services.list_notes(db):
        print("总谱已有数据，跳过播种。")
    else:
        for no, pitch in {1: 60, 2: 62, 3: 64, 4: 65}.items():
            services.upsert_note(db, no, pitch)
        v1 = services.issue_part(db, "降B单簧管", 2)
        v2 = services.issue_part(db, "F圆号", -5)
        db.commit()
        print(f"已播种 4 个音符，并发出版 {v1}（降B +2）、版 {v2}（F -5）。")
