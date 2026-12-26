"""直接写 file 表 + 落盘，把旧消息里的 ComfyUI:8188 图片换成本地同源地址（修 "oI" 占位）。"""

import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid

import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "tools"))
import cmp_paths as _cp  # 路径来自 config/paths.json
DB = _cp.path("webui_db")
UPLOADS = _cp.path("uploads_dir")
COMFY_OUT = _cp.path("comfyui_output")
USER_ID = "ebdcbc0b-e7a2-45ef-88b1-70cadf9ea010"

con = sqlite3.connect(DB)
cur = con.cursor()

# 已有的孤儿文件（之前上传报错时已落盘但没入库），按文件名复用
orphans = {}
for fn in os.listdir(UPLOADS):
    for key in ("gen_00002_.png", "gen_00003_.png", "gen_00004_.png"):
        if fn.endswith("_" + key):
            orphans[key] = os.path.join(UPLOADS, fn)


def ensure_file(comfy_rel: str, subfolder: str = "nyalia") -> str:
    """确保图片在面板存储里且有 file 记录，返回 file id"""
    name = os.path.basename(comfy_rel)
    src = os.path.join(COMFY_OUT, subfolder, name)
    dest = orphans.get(name)
    if dest and os.path.exists(dest):
        with open(dest, "rb") as f:
            data = f.read()
    else:
        with open(src, "rb") as f:
            data = f.read()
        fid0 = str(uuid.uuid4())
        dest = os.path.join(UPLOADS, f"{fid0}_{name}")
        with open(dest, "wb") as f:
            f.write(data)
    fid = str(uuid.uuid4())
    meta = {
        "name": name,
        "content_type": "image/png",
        "size": len(data),
        "file_hash": hashlib.sha256(data).hexdigest(),
        "data": {},
    }
    cur.execute(
        "insert into file (id, user_id, filename, meta, created_at, hash, data, updated_at, path) "
        "values (?,?,?,?,?,?,?,?,?)",
        (fid, USER_ID, name, json.dumps(meta, ensure_ascii=False), int(time.time()), None, None, int(time.time()), dest),
    )
    return fid


rows = cur.execute("select id, files, chat_id from chat_message where files like '%8188/view%'").fetchall()
print("待修消息:", len(rows))
for mid, files_json, chat_id in rows:
    files = json.loads(files_json)
    out = []
    for f in files:
        url = f.get("url", "")
        if "8188/view" not in url:
            out.append(f)
            continue
        name = f.get("name") or "image.png"
        try:
            fid = ensure_file(name)
        except Exception as e:
            print("  处理失败", name, e)
            out.append(f)
            continue
        out.append(
            {
                "type": "image",
                "id": fid,
                "url": f"/api/v1/files/{fid}/content",
                "name": name,
                "content_type": "image/png",
            }
        )
        # 同时补一条 chat_file 关联
        cur.execute(
            "insert into chat_file (id, user_id, chat_id, file_id, message_id, created_at, updated_at) "
            "values (?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), USER_ID, chat_id, fid, mid, int(time.time()), int(time.time())),
        )
        print("  ok", name, "->", fid)
    cur.execute("update chat_message set files = ? where id = ?", (json.dumps(out, ensure_ascii=False), mid))

con.commit()
print("剩余:", cur.execute("select count(*) from chat_message where files like '%8188/view%'").fetchone()[0])
con.close()
