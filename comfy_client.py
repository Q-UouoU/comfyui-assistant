"""ComfyUI 极简客户端 —— 只用标准库，不装依赖。

设计原则（针对旧项目踩过的坑）：
1. 400 必须把 ComfyUI 的响应体原样抛出来，绝不吞成 "HTTP Error 400"
2. 提交前校验 ckpt / lora 名字是否在 /object_info 的枚举里（这是旧项目 0/3 的根因）
3. 不做自动重试，失败就失败，由人决定
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE = os.environ.get("COMFY_BASE", "http://127.0.0.1:8188")
CLIENT_ID = uuid.uuid4().hex


def _get(path, timeout=60):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(path, payload, timeout=60):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # 关键：把响应体读出来
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(
            "ComfyUI 拒绝了工作流 HTTP %s\n%s" % (e.code, _pretty_error(body))
        ) from None


def _pretty_error(body):
    try:
        j = json.loads(body)
        if "node_errors" in j:
            lines = []
            for nid, ne in j["node_errors"].items():
                lines.append("节点 %s (%s): %s" % (nid, ne.get("class_type"), ne.get("errors")))
            return "error=%s\n%s" % (j.get("error"), "\n".join(lines))
        return body
    except Exception:
        return body[:2000]


def object_info():
    return _get("/object_info", timeout=120)


def validate(wf):
    """提交前自检：模型名必须在枚举里。返回问题列表。"""
    oi = object_info()
    problems = []
    for nid, node in wf.items():
        ct = node.get("class_type")
        if ct == "CheckpointLoaderSimple":
            name = node["inputs"].get("ckpt_name")
            allowed = oi["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
            if name not in allowed:
                problems.append("节点%s ckpt 不存在: %r" % (nid, name))
        if ct == "LoraLoader":
            name = node["inputs"].get("lora_name")
            allowed = oi["LoraLoader"]["input"]["required"]["lora_name"][0]
            if name not in allowed:
                problems.append("节点%s lora 不存在: %r" % (nid, name))
    return problems


def load(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def find_text_node(wf, placeholder="__USER_PROMPT__"):
    for nid, node in wf.items():
        if node.get("class_type") == "CLIPTextEncode" and node["inputs"].get("text") == placeholder:
            return nid
    raise KeyError("工作流里没有找到 text == %s 的节点" % placeholder)


def find_seed_nodes(wf):
    return [nid for nid, n in wf.items()
            if n.get("class_type", "").startswith("KSampler") and "seed" in n.get("inputs", {})]


def find_save_node(wf):
    for nid, node in wf.items():
        if node.get("class_type") == "SaveImage":
            return nid
    raise KeyError("工作流里没有 SaveImage 节点")


def prepare(wf, prompt, seed, prefix=None):
    """就地改用户提示词 / 种子 / 文件名前缀。"""
    tn = find_text_node(wf)
    wf[tn]["inputs"]["text"] = prompt
    for nid in find_seed_nodes(wf):
        wf[nid]["inputs"]["seed"] = seed
    if prefix:
        wf[find_save_node(wf)]["inputs"]["filename_prefix"] = prefix
    return wf


def submit(wf):
    return _post("/prompt", {"prompt": wf, "client_id": CLIENT_ID})["prompt_id"]


def wait(pid, poll=2.0, timeout=900, verbose=True):
    """阻塞等结果。超时抛异常，不自动重试。"""
    start = time.time()
    while time.time() - start < timeout:
        h = _get("/history/" + pid)
        if pid in h:
            entry = h[pid]
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                msgs = status.get("messages", [])
                raise RuntimeError("ComfyUI 执行报错: %s" % json.dumps(msgs, ensure_ascii=False)[:3000])
            return entry
        if verbose:
            q = _get("/queue")
            running = sum(1 for it in q.get("queue_running", []) if it[1] == pid)
            pending = sum(1 for it in q.get("queue_pending", []) if it[1] == pid)
            print("    …%.0fs  %s" % (time.time() - start,
                                      "采样中" if running else ("排队中" if pending else "等待")))
        time.sleep(poll)
    raise TimeoutError("超过 %ss 没出结果" % timeout)


def outputs(entry):
    """返回 [(filename, subfolder, type), ...]"""
    res = []
    for nid, out in entry.get("outputs", {}).items():
        for img in out.get("images", []):
            res.append((img["filename"], img.get("subfolder", ""), img.get("type", "output")))
    return res


def download(filename, subfolder, type_, dest_dir):
    q = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder, "type": type_})
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, filename)
    with urllib.request.urlopen(BASE + "/view?" + q, timeout=120) as r, open(dest, "wb") as f:
        f.write(r.read())
    return dest


def cancel(pid):
    """从队列删除；已在采样中的再发 /interrupt。"""
    try:
        _post("/queue", {"delete": [pid]})
    except Exception as e:
        print("    取消队列失败:", e)
    try:
        _post("/interrupt", {})
    except Exception:
        pass


def run_once(path, prompt, seed, dest_dir, prefix=None, timeout=900):
    wf = load(path)
    problems = validate(wf)
    if problems:
        raise RuntimeError("工作流自检未通过:\n  " + "\n  ".join(problems))
    prepare(wf, prompt, seed, prefix)
    t0 = time.time()
    pid = submit(wf)
    print("  已提交 %s (seed=%s)" % (pid, seed))
    entry = wait(pid, timeout=timeout)
    elapsed = time.time() - t0
    files = []
    for fn, sub, tp in outputs(entry):
        files.append(download(fn, sub, tp, dest_dir))
    return {"prompt_id": pid, "seed": seed, "elapsed": elapsed, "files": files}