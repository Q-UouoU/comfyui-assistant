# 推送 krea2-edit skill 内容（）。以前这份 skill 一直停留在旧路由表，
# 与 KREA_SYS 打架，导致模型仍然选 krea2_inpaint。skill 表没有推送脚本，这里按 DB 直写。
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL_ID = "de250531adbe4e44a7faf884e2794a49"

# 走路径总闸，不再写死本地路径（换机器/打包后自动跟随 config\paths.json）
sys.path.insert(0, str(ROOT / "tools"))
import cmp_paths  # noqa: E402

DB = Path(cmp_paths.path("webui_db"))
if not DB.exists():
    raise SystemExit(f"找不到数据库: {DB}（检查 config\\paths.json 的 openwebui_root）")

md = (ROOT / "skills" / "krea2-edit.md").read_text(encoding="utf-8")
print("本地 skill 字符数:", len(md))

c = sqlite3.connect(str(DB))
before = c.execute("select length(content) from skill where id=?", (SKILL_ID,)).fetchone()
print("库内原字符数:", before)
row = c.execute("select name, meta from skill where id=?", (SKILL_ID,)).fetchone()
print("name:", row[0], "| meta:", (row[1] or "")[:200])

now = int(time.time())
c.execute("update skill set content=?, updated_at=? where id=?", (md, now, SKILL_ID))
c.commit()
after = c.execute("select length(content), content like '%保不住款式%' from skill where id=?", (SKILL_ID,)).fetchone()
print("库内新字符数 / 含新判据:", after)
c.close()