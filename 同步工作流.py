"""把 workflows/txt2img_hires.api.json 同步进 Open WebUI 的数据库配置。

为什么需要这一步：
    Open WebUI 把工作流存在数据库里（images.connections），启动时只在「数据库还没有
    这条配置」时才用环境变量初始化。所以改完 json 文件，光重启是不生效的，
    必须先跑一次这个脚本，再重启面板。

用法：
    python 同步工作流.py            # 同步主工作流
    python 同步工作流.py --show     # 只看数据库里现在存的是什么
"""
import argparse
import json
import os
import sqlite3
import sys

import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "tools"))
import cmp_paths as _cp  # 路径来自 config/paths.json
DB = _cp.path("webui_db")
HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOW = os.path.join(HERE, "workflows", "txt2img_hires.api.json")

# 节点映射：Open WebUI 把用户输入填到哪些节点的哪个字段
NODES = [
    {"type": "prompt",          "node_ids": ["4"],       "key": "text"},
    {"type": "negative_prompt", "node_ids": ["5"],       "key": "text"},
    {"type": "width",           "node_ids": ["7"],       "key": "width"},
    {"type": "height",          "node_ids": ["7"],       "key": "height"},
    {"type": "steps",           "node_ids": ["8", "10"], "key": "steps"},
    {"type": "seed",            "node_ids": ["8", "10"], "key": "seed"},
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(DB):
        sys.exit("数据库不存在，先启动一次面板：%s" % DB)

    con = sqlite3.connect(DB)
    cur = con.cursor()

    if args.show:
        cur.execute("SELECT value FROM config WHERE key='images.connections'")
        row = cur.fetchone()
        if not row:
            sys.exit("数据库里还没有 images.connections")
        conns = json.loads(row[0])
        cfg = conns[0]["config"]
        wf = json.loads(cfg["workflow"])
        print("连接名   :", conns[0]["name"])
        print("地址     :", conns[0]["url"])
        print("尺寸/步数:", cfg["size"], "/", cfg["steps"])
        print("节点数   :", len(wf))
        print("4 号节点 :", wf["4"]["inputs"].get("text"))
        print("ckpt     :", wf["1"]["inputs"].get("ckpt_name"))
        print("放大     :", wf["9"]["class_type"], wf["9"]["inputs"].get("scale_by"),
              wf["9"]["inputs"].get("upscale_method"))
        return

    with open(WORKFLOW, "r", encoding="utf-8") as f:
        wf_text = f.read()
    wf = json.loads(wf_text)  # 早失败

    # 1) 权威位置：images.connections[0].config
    cur.execute("SELECT value FROM config WHERE key='images.connections'")
    row = cur.fetchone()
    if not row:
        sys.exit("数据库里还没有 images.connections，先启动一次面板再同步")
    conns = json.loads(row[0])
    if not conns:
        sys.exit("images.connections 是空的")
    conns[0]["config"]["workflow"] = wf_text
    conns[0]["config"]["nodes"] = NODES
    conns[0]["config"]["size"] = "1216x832"
    conns[0]["config"]["steps"] = 30
    cur.execute("UPDATE config SET value=? WHERE key='images.connections'",
                (json.dumps(conns, ensure_ascii=False),))

    # 2) 兼容位置：老版本键
    for key, val in (
        ("image_generation.comfyui.workflow", wf_text),
        ("image_generation.comfyui.nodes", json.dumps(NODES, ensure_ascii=False)),
        ("image_generation.size", json.dumps("1216x832")),
        ("image_generation.steps", json.dumps(30)),
    ):
        cur.execute("UPDATE config SET value=? WHERE key=?", (val, key))

    con.commit()
    con.close()

    print("已同步工作流 -> %s" % DB)
    print("  节点数 %d，ckpt = %s" % (len(wf), wf["1"]["inputs"]["ckpt_name"]))
    print("  二次采样 %s ×%s" % (wf["9"]["inputs"]["upscale_method"], wf["9"]["inputs"]["scale_by"]))
    print("  步数 %s，CFG %s，denoise %s"
          % (wf["8"]["inputs"]["steps"], wf["8"]["inputs"]["cfg"], wf["10"]["inputs"]["denoise"]))
    print("\n下一步：重启面板（关闭后重新运行 启动面板.ps1）")


if __name__ == "__main__":
    main()