# -*- coding: utf-8 -*-
"""本地 Danbooru tag 词典（数据来自 HuggingFace 两个 CC BY 4.0 数据集）

数据目录：ComfyUI助手/data/tagdict/
  tags.parquet             Mexes/danbooru-tag-taxonomy     —— 112,570 个 tag 的分类 + 别名 + 热度
  phrases.parquet          Mexes/booru-tags-to-natural-language —— 26,302 个 tag 的英文短语
  characters.parquet       Mexes/booru-tags-to-natural-language —— 4,633 个角色的性别信号
  character_traits.parquet Mexes/booru-tags-to-natural-language —— 角色常见外观/服装特征占比

本模块只做「确定性查表」，不经过大模型、不改模型输出倾向：
  normalize_prompt(text)  只把命中词典的 tag 段做别名归一（qipao -> china_dress 这类），
                          没命中的自然语言片段一个字符都不动，权重括号 (tag:1.2) 原样保留。
  tags_to_prose(tags)     把 tag 列表按 phrases 拼成英文自然语言句子（可选功能，默认不自动启用）。
  character_traits(name)  点名角色时返回其高频特征 tag。
  tag_info(tag)           返回单个 tag 的 slot / 分类 / 热度 / 别名。

进程内懒加载一次、常驻内存（tags 约 0.6s，其余 <0.05s）。
"""
from __future__ import annotations

import os
import re
import threading

# 数据目录跟着本文件走（<项目根>/data/tagdict），不写死盘符
DEFAULT_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "tagdict")

# 男性角色档案会继承同框女性的特征（README 明确提醒），男性角色按需跳过这几个明显女性向的 tag
_MALE_SKIP = {
    "breasts", "large_breasts", "huge_breasts", "medium_breasts", "small_breasts",
    "flat_chest", "cleavage", "bra", "panties", "lingerie", "garter_straps",
    "cameltoe", "areolae", "nipples", "bikini", "micro_bikini",
}

# 复合短语拆分（）：整段查不到时，剥掉前面的颜色/左右/长短等修饰词，
# 把剩下的词根换成标准 tag。例："blue pleated skirt" -> "blue pleated_skirt"，
# "left hand on hip" -> "left hand_on_own_hip"。只剥 1~2 个修饰词，只认"后缀"，
# 避免把自然语言句子里的普通词误替换。
_COMPOUND_MODIFIERS = {
    # 颜色
    "red", "blue", "white", "black", "pink", "blonde", "blond", "golden", "gold", "silver",
    "green", "purple", "yellow", "brown", "orange", "grey", "gray", "aqua", "cyan", "navy",
    "crimson", "scarlet", "pastel", "violet", "beige", "ivory",
    # 明暗/大小/长短/左右
    "dark", "light", "pale", "bright", "deep", "pinkish", "long", "short", "big", "small",
    "large", "little", "huge", "tiny", "left", "right", "upper", "lower", "high", "low",
    "soft", "warm", "cool", "gentle", "thin", "thick", "wide", "narrow",
}
_COMPOUND_MAX_MODIFIERS = 2   # 最多剥掉几个修饰词
_COMPOUND_MAX_SUFFIX = 3      # 词根最多几个词
_COMPOUND_MIN_POSTS = 5000    # 词根热度下限（防冷门同名噪声）
_COMPOUND_MIN_CONF = 0.85     # 词根置信度下限（别名映射太勉强的不要，如 sailor_uniform -> sailor 只有 0.80）
_COMPOUND_SKIP_CATS = {"character", "copyright"}

_SKIP_WHO_MULTI = ("doer", "receiver")
_NEED_PARTNER = ("female", "male")

# 中文名 -> Danbooru tag（）：数据来自 ame-la/danbooru-tags-data-zh（HF，MITNC-1.0，2026-12）
# 只收「角色 / 作品」两类的**官方中文译名**（不收别名/昵称：别名里混着「少女」「大小姐」这类日常词），
# 与 general.csv 中文译名撞车的普通词、以及几个过于通用的作品名一律不参与替换。
_ZH_BLOCK = {"鲜血", "纯洁", "日常", "死神", "原创", "超人", "朋友", "花园", "五月", "四季", "将军", "团长"}
# 2~3 字的短名（如「琪露诺」「皮卡丘」）容易和日常词撞车（「少女」「大小姐」「女仆」都是某些冷门角色的官方译名），
# 只有单独出现在「名字位置」（两侧是标点/空白/开头结尾，或「画琪露诺」这种「画」后紧贴）时才替换；4 字及以上直接替换。
_ZH_SHORT_MAX = 3
_ZH_STRICT = set("，,。.！!？?、；;：:（）()《》「」【】[]\"'“”‘’ \n\t")
_ZH_CACHE_VERSION = 4

# 角色特征第二数据源（）：Sn0w123/booru-characters（HF，MIT，22,474 个角色，Danbooru 帖子共现统计）
# 每个角色有 characteristics（外观：发色/瞳色/发型…，出现率 ≥35%）+ clothing（服装，≥15%）。
# 词典自带的 character_traits.parquet 只有 4,621 个热门角色，冷门角色（如岩永琴子）靠这份兜底。
_BC_FILE = "booru_characters.jsonl"
_BC_MAX_ADD = 6   # 自动补特征时最多追加几个 tag


def _has_cjk(s: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in s)


def _load_zh_names(data_dir: str):
    """读 data/tagdict/zh/{character,copyright,general}.csv，返回 {中文名: tag}。"""
    import csv
    import os

    zhdir = os.path.join(data_dir, "zh")
    general_zh = set()
    gpath = os.path.join(zhdir, "general.csv")
    if os.path.exists(gpath):
        try:
            with open(gpath, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    z = (row.get("zh") or "").strip()
                    if z:
                        general_zh.add(z)
        except Exception:
            pass

    keys = {}
    for fn, min_len in (("character.csv", 2), ("copyright.csv", 3)):
        path = os.path.join(zhdir, fn)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                tag = (row.get("tag") or "").strip()
                zh = (row.get("zh") or "").strip()
                try:
                    cnt = int(row.get("count") or 0)
                except Exception:
                    cnt = 0
                if not tag or len(zh) < min_len or not _has_cjk(zh):
                    continue
                if zh in general_zh or zh in _ZH_BLOCK:
                    continue
                # 同名多个 tag 时取图数最多的那个
                old = keys.get(zh)
                if old is None or cnt > old[1]:
                    keys[zh] = (tag, cnt)
    return {k: v[0] for k, v in keys.items()}


class TagDict:
    def __init__(self, data_dir: str = DEFAULT_DATA_DIR):
        import os

        tpath = os.path.join(data_dir, "tags.parquet")
        ppath = os.path.join(data_dir, "phrases.parquet")
        cpath = os.path.join(data_dir, "characters.parquet")
        trpath = os.path.join(data_dir, "character_traits.parquet")
        cache = os.path.join(data_dir, "tagdict.cache.pkl")

        # 优先读 pickle 缓存（比每次 import pyarrow 读 parquet 快一个数量级）；parquet 更新后自动重建
        srcs = [tpath, ppath, cpath, trpath]
        bcpath = os.path.join(data_dir, _BC_FILE)
        if os.path.exists(bcpath):
            srcs.append(bcpath)
        zhdir = os.path.join(data_dir, "zh")
        for fn in ("character.csv", "copyright.csv", "general.csv"):
            p = os.path.join(zhdir, fn)
            if os.path.exists(p):
                srcs.append(p)
        try:
            if os.path.exists(cache) and all(
                (not os.path.exists(s)) or os.path.getmtime(cache) >= os.path.getmtime(s) for s in srcs
            ):
                import pickle
                with open(cache, "rb") as f:
                    cached = pickle.load(f)
                if (
                    isinstance(cached, dict)
                    and cached.get("_canonical")
                    and cached.get("_zh_cache_version") == _ZH_CACHE_VERSION
                ):
                    self.__dict__.update(cached)
                    return
        except Exception:
            pass

        # 只用 pyarrow 读 parquet：不引入 pandas（省 ~0.7s 导入时间）
        import pyarrow.parquet as pq

        # ---- tags.parquet：标准名 + 别名 + 分类元数据 ----
        tb = pq.read_table(tpath, columns=["tag", "aliases"])
        tag_col = [str(x) for x in tb.column("tag").to_pylist()]
        al_col = tb.column("aliases").to_pylist()
        self._canonical = {t.lower(): t for t in tag_col}   # 小写 tag -> 标准写法
        self._aliases = {}                                  # 小写 alias -> 标准 tag
        for tg, als in zip(tag_col, al_col):
            if not als:
                continue
            for a in als:
                a = str(a).strip().lower()
                if a and a not in self._canonical and a not in self._aliases:
                    self._aliases[a] = tg
        del tb, al_col

        mt = pq.read_table(tpath, columns=[
            "tag", "danbooru_category", "category", "subcategory", "slot",
            "confidence", "status", "post_count",
        ]).to_pydict()
        self._meta = {}
        for tg, dc, cat, sub, sl, cf, st, pc in zip(
            mt["tag"], mt["danbooru_category"], mt["category"], mt["subcategory"],
            mt["slot"], mt["confidence"], mt["status"], mt["post_count"],
        ):
            self._meta[str(tg)] = (
                str(dc), str(cat), str(sub), str(sl), float(cf), str(st), int(pc),
            )
        del mt

        # ---- phrases.parquet：tag -> 英文短语（同 tag 多行时优先 danbooru、再优先人工检查过）----
        pt = pq.read_table(ppath, columns=[
            "tag", "source", "kind", "text", "slot", "review", "who", "partner",
        ]).to_pydict()
        quality = {"by_hand": 0, "fixed": 1, "ok": 2}
        self._phrases = {}
        for tg, src, kind, text, sl, rev, who, partner in zip(
            pt["tag"], pt["source"], pt["kind"], pt["text"], pt["slot"],
            pt["review"], pt["who"], pt["partner"],
        ):
            tag = str(tg)
            src = str(src)
            rec = {
                "tag": tag, "source": src, "kind": str(kind), "text": str(text),
                "slot": str(sl), "review": str(rev),
                "who": who if isinstance(who, str) and who else "",
                "partner": partner if isinstance(partner, str) and partner else "",
            }
            old = self._phrases.get(tag)
            if old is None:
                self._phrases[tag] = rec
                continue
            old_rank = (0 if old["source"] == "danbooru" else 1, quality.get(old["review"], 9))
            new_rank = (0 if src == "danbooru" else 1, quality.get(rec["review"], 9))
            if new_rank < old_rank:
                self._phrases[tag] = rec
        del pt

        # ---- characters.parquet：性别信号 ----
        self._characters = {}
        try:
            ct = pq.read_table(cpath).to_pydict()
            for name, sg, sb in zip(ct["character"], ct["solo_1girl"], ct["solo_1boy"]):
                self._characters[str(name)] = {
                    "solo_1girl": float(sg) if sg == sg and sg is not None else 0.0,
                    "solo_1boy": float(sb) if sb == sb and sb is not None else 0.0,
                }
            del ct
        except Exception:
            pass

        # ---- character_traits.parquet：角色高频外观/服装特征 ----
        self._traits = {}
        try:
            tt = pq.read_table(trpath).to_pydict()
            tmap = self._traits
            for name, tg, sl, sh in zip(tt["character"], tt["tag"], tt["slot"], tt["share"]):
                tmap.setdefault(str(name), []).append((str(tg), str(sl), float(sh)))
            for k in tmap:
                tmap[k].sort(key=lambda x: -x[2])
            del tt
        except Exception:
            self._traits = {}

        # ---- zh/*.csv：中文角色名/作品名 -> tag（）----
        try:
            self._zh_names = _load_zh_names(data_dir)
        except Exception:
            self._zh_names = {}
        self._zh_max_len = max((len(k) for k in self._zh_names), default=0)
        self._zh_cache_version = _ZH_CACHE_VERSION

        # ---- booru_characters.jsonl：角色特征第二数据源（）----
        self._bc = {}
        try:
            import json

            if os.path.exists(bcpath):
                with open(bcpath, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            o = json.loads(line)
                        except Exception:
                            continue
                        nm = _key(o.get("name") or "")
                        if not nm:
                            continue
                        self._bc[nm] = {
                            "chars": [str(t) for t in (o.get("characteristics") or [])],
                            "clothes": [str(t) for t in (o.get("clothing") or [])],
                            "gender": str(o.get("gender") or ""),
                            "copyright": [str(t) for t in (o.get("copyright") or [])],
                        }
        except Exception:
            self._bc = {}

        # 写 pickle 缓存（失败无所谓，下次重建）
        try:
            import pickle
            keep = ("_canonical", "_aliases", "_meta", "_phrases", "_characters", "_traits",
                    "_zh_names", "_zh_max_len", "_zh_cache_version", "_bc")
            with open(cache, "wb") as f:
                pickle.dump({k: self.__dict__.get(k) for k in keep}, f, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception:
            pass

    # ---------- 基础查询 ----------
    def canonical(self, tag: str):
        """返回词典里的标准写法（含别名归一），不命中返回 None。"""
        if not tag:
            return None
        k = _key(tag)
        hit = self._canonical.get(k)
        if hit:
            return hit
        hit = self._aliases.get(k)
        if hit:
            return hit
        return None

    def tag_info(self, tag: str):
        """返回 tag 的分类信息（slot/category/post_count…），不命中返回 None。"""
        c = self.canonical(tag)
        if not c:
            return None
        k = c.lower()
        m = self._meta.get(c) or self._meta.get(k)
        if not m:
            return None
        dc, cat, sub, sl, cf, st, pc = m
        return {
            "tag": c,
            "danbooru_category": dc,
            "category": cat,
            "subcategory": sub,
            "slot": sl,
            "confidence": cf,
            "status": st,
            "post_count": pc,
        }

    def slot(self, tag: str):
        info = self.tag_info(tag)
        return info.get("slot") if info else None

    def phrase(self, tag: str):
        c = self.canonical(tag) or _key(tag)
        return self._phrases.get(c)

    # ---------- 1) 提示词归一：只动命中的 tag ----------
    def normalize_prompt(self, text: str, report: list = None) -> str:
        """按逗号切段逐段查词典；命中的 tag 换成标准写法，其余原样保留（含空格、权重括号）。"""
        if not text:
            return text
        parts = str(text).split(",")
        out = []
        for raw in parts:
            new = self._normalize_token(raw, report)
            out.append(new)
        return ",".join(out)

    def _normalize_token(self, raw: str, report: list = None) -> str:
        lead = raw[: len(raw) - len(raw.lstrip())]
        trail = raw[len(raw.rstrip()):]
        core = raw.strip()
        if not core:
            return raw
        prefix, inner, suffix = _unwrap_weight(core)
        if not inner:
            return raw
        stem_tail = ""
        probe = inner
        stripped = probe.strip().rstrip(".;")
        if stripped != probe.strip():
            stem_tail = probe.strip()[len(stripped):]
        hit = self.canonical(stripped)
        if hit:
            new_core = prefix + hit + stem_tail + suffix
        else:
            comp = self._split_compound(stripped)
            if not comp:
                return raw
            new_core = prefix + comp + stem_tail + suffix
        if new_core == core:
            return raw
        if report is not None:
            report.append((core, new_core))
        return lead + new_core + trail

    def _split_compound(self, text: str):
        """剥掉开头的颜色/左右等修饰词后，若剩余词根是已知 tag 则替换为标准写法；否则返回 None。"""
        words = [w for w in re.split(r"[\s_]+", text.strip()) if w]
        n_words = len(words)
        if n_words < 2 or n_words > _COMPOUND_MAX_MODIFIERS + _COMPOUND_MAX_SUFFIX:
            return None
        lw = [w.lower() for w in words]
        # k = 剥掉的修饰词个数（1..2），剩下的整体作为词根去查
        for k in range(1, min(_COMPOUND_MAX_MODIFIERS, n_words - 1) + 1):
            if not all(w in _COMPOUND_MODIFIERS for w in lw[:k]):
                break
            rest = lw[k:]
            if len(rest) > _COMPOUND_MAX_SUFFIX:
                continue
            hit = self.canonical("_".join(rest))
            if not hit or "(" in hit:
                continue
            info = self.tag_info(hit) or {}
            if (info.get("post_count") or 0) < _COMPOUND_MIN_POSTS:
                continue
            if (info.get("confidence") or 0) < _COMPOUND_MIN_CONF:
                continue
            if info.get("status") != "approved":
                continue
            if info.get("danbooru_category") in _COMPOUND_SKIP_CATS:
                continue
            new_text = " ".join(words[:k] + [hit])
            if new_text != text.strip():
                return new_text
        return None

    # ---------- 1b) 中文名补 tag（入口用） ----------
    def rewrite_chinese_names(self, text: str, report: list = None) -> str:
        """把文本里的中文角色名/作品名就地补上标准 tag：岩永琴子 -> 岩永琴子(iwanaga_kotoko)。

        最长匹配优先，只动命中名字的那几个字，其他中文/标点/英文原样。
        """
        if not text or not getattr(self, "_zh_names", None):
            return text
        s = str(text)
        table = self._zh_names
        maxlen = self._zh_max_len
        out = []
        i = 0
        n = len(s)
        while i < n:
            hit = None
            for L in range(min(maxlen, n - i), 1, -1):
                seg = s[i:i + L]
                tag = table.get(seg)
                if not tag:
                    continue
                if L <= _ZH_SHORT_MAX:
                    left = s[i - 1] if i > 0 else " "
                    right = s[i + L] if i + L < n else " "
                    left_ok = left in _ZH_STRICT or (
                        left == "画" and (i < 2 or s[i - 2] in _ZH_STRICT)
                    )
                    if not left_ok or right not in _ZH_STRICT:
                        continue
                hit = (seg, tag)
                break
            if hit:
                out.append("%s(%s)" % hit)
                if report is not None:
                    report.append(hit)
                i += len(hit[0])
            else:
                out.append(s[i])
                i += 1
        return "".join(out)

    # ---------- 2) tag -> 英文自然语言 ----------
    def tags_to_prose(self, tags, count: int = 1, gender: str = "auto",
                      include_scene: bool = True, allow_plain: bool = True,
                      report: dict = None) -> str:
        """把 tag 列表按 phrases 拼成英文句子。

        tags: 逗号分隔字符串或列表；count: 画面人数；gender: auto / girl / boy / other
        未收录短语的 tag 不丢，放进 report['leftover'] 由调用方决定怎么用。
        """
        if isinstance(tags, str):
            tag_list = [t.strip() for t in tags.split(",") if t.strip()]
        else:
            tag_list = [str(t).strip() for t in (tags or []) if str(t).strip()]

        if gender == "auto":
            gender = self._guess_gender(tag_list)

        if count > 1:
            subj, poss = "They", "their"
        elif gender == "boy":
            subj, poss = "He", "his"
        elif gender == "other":
            subj, poss = "They", "their"
        else:
            subj, poss = "She", "her"

        bucket = {"is": [], "with": [], "has": [], "wears": [], "framing": [], "scene": []}
        leftover = []
        seen = set()
        for tag in tag_list:
            ph = self.phrase(tag)
            if not ph:
                # 短语表只收「不像英语」的 tag；普通 tag 按槽位退回直译（twintails -> twin tails）
                if allow_plain:
                    info = self.tag_info(tag)
                    slot = (info or {}).get("slot", "")
                    cat, _, sub = slot.partition(":")
                    if info and info["status"] == "approved":
                        plain = (self.canonical(tag) or tag).replace("_", " ").strip()
                        if cat == "appearance" and sub in ("hair", "eyes", "anatomy"):
                            self._push(bucket, seen, "has", plain)
                            continue
                        if cat == "clothing":
                            self._push(bucket, seen, "wears", plain)
                            continue
                leftover.append(tag)
                continue
            who = ph.get("who", "")
            partner = ph.get("partner", "")
            if count <= 1 and partner in _NEED_PARTNER:
                # 需要另一个人的动作，单人画面里不硬拼
                leftover.append(tag)
                continue
            if count > 1 and who in _SKIP_WHO_MULTI:
                # 多人画面里的 doer/receiver 归属需要额外信息，保守跳过
                leftover.append(tag)
                continue
            kind = ph.get("kind")
            if kind not in bucket:
                leftover.append(tag)
                continue
            if kind == "scene" and not include_scene:
                continue
            text = ph["text"].replace("{pos}", poss).strip()
            k = text.lower()
            if not text or k in seen:
                continue
            seen.add(k)
            bucket[kind].append(text)

        sents = []
        be = "are" if subj == "They" else "is"
        if bucket["is"]:
            s = f"{subj} {be} " + ", ".join(bucket["is"])
            if bucket["with"]:
                s += ", with " + ", ".join(bucket["with"])
            sents.append(s + ".")
        elif bucket["with"]:
            sents.append(f"{subj} {be} shown with " + ", ".join(bucket["with"]) + ".")
        if bucket["has"]:
            sents.append(f"{subj} has " + ", ".join(bucket["has"]) + ".")
        if bucket["wears"]:
            sents.append(f"{subj} wears " + ", ".join(bucket["wears"]) + ".")
        if bucket["framing"]:
            sents.append("The image is " + ", ".join(bucket["framing"]) + ".")
        if bucket["scene"]:
            scene = ", ".join(bucket["scene"])
            sents.append(scene[:1].upper() + scene[1:] + ".")

        if report is not None:
            report["leftover"] = leftover
            report["used"] = sorted(seen)
        return " ".join(sents)

    @staticmethod
    def _push(bucket, seen, kind, text):
        k = text.lower()
        if text and k not in seen:
            seen.add(k)
            bucket[kind].append(text)

    def _guess_gender(self, tag_list) -> str:
        girl = boy = 0.0
        for tag in tag_list:
            key = self.canonical(tag)
            if not key:
                continue
            c = self._characters.get(key)
            if c:
                girl = max(girl, c["solo_1girl"])
                boy = max(boy, c["solo_1boy"])
            low = key.lower()
            if low in ("1boy", "male_focus", "solo_male"):
                boy = max(boy, 0.6)
            elif low in ("1girl", "female_focus", "solo_female"):
                girl = max(girl, 0.6)
        if boy > girl and boy >= 0.5:
            return "boy"
        if girl >= 0.5 or boy == 0:
            return "girl"
        return "other"

    # ---------- 3) 角色高频特征 ----------
    def character_traits(self, name: str, top_n: int = 8, min_share: float = 0.25,
                         gender_filter: bool = True) -> list:
        """返回角色最常见的外观/服装/装备 tag（按占比降序）。角色不在表中返回 []。"""
        key = _key(name)
        traits = self._traits.get(key)
        if not traits:
            # 允许传中文别名场景外的“带空格写法”已由 _key 处理；再试一次别名表
            c = self.canonical(key)
            traits = self._traits.get(c) if c else None
        if not traits:
            # 热门角色表没有 → 用 booru-characters 兜底（只给外观特征）
            bc = self._bc.get(key) or (self._bc.get(self.canonical(key) or "") or None)
            if not bc or not bc.get("chars"):
                return []
            return list(bc["chars"])[: max(1, int(top_n))]
        c = self._characters.get(key) or {}
        male = c.get("solo_1boy", 0.0) >= 0.5
        out = []
        for tag, slot, share in traits:
            if share < min_share:
                break
            if gender_filter and male and tag in _MALE_SKIP:
                continue
            out.append(tag)
            if len(out) >= max(1, int(top_n)):
                break
        return out

    def has_character(self, name: str) -> bool:
        k = _key(name)
        return k in self._characters or k in self._traits or k in getattr(self, "_bc", {})

    # ---------- 3b) 角色外观特征自动补全（） ----------
    def fill_character_traits(self, text: str, report: list = None, max_add: int = _BC_MAX_ADD) -> str:
        """提示词里出现某角色 tag 时，把该角色高频外观特征（发色/瞳色/发型…）补到末尾。

        只补 characteristics（外观），不补 clothing（服装会和用户指定的衣服打架）；
        提示词里已有的 tag 不重复补；没点名任何角色时原样返回。
        """
        if not text:
            return text
        s = str(text)
        parts = s.split(",")
        present = set()
        chars = []
        for p in parts:
            _, inner, _ = _unwrap_weight(p.strip())
            k = _key(inner)
            if not k:
                continue
            present.add(k)
            info = self._bc.get(k)
            if info and info.get("chars"):
                chars.append(info)
        if not chars:
            return text
        add = []
        for info in chars:
            for t in info["chars"]:
                tk = _key(t)
                if tk and tk not in present and tk not in add:
                    add.append(t)
                    present.add(tk)
                if len(add) >= max_add:
                    break
            if len(add) >= max_add:
                break
        if not add:
            return text
        if report is not None:
            report.extend(add)
        return s.rstrip() + ", " + ", ".join(add)


def _key(tag: str) -> str:
    return str(tag or "").strip().strip(" .;").lower().replace(" ", "_")


def _unwrap_weight(core: str):
    """拆 SD 权重语法 (x) / ((x)) / (x:1.2)，返回 (前缀, 内部, 后缀)；不是权重写法就原样返回。"""
    n_open = len(core) - len(core.lstrip("("))
    n_close = len(core) - len(core.rstrip(")"))
    if n_open and n_open == n_close and n_open <= 3:
        inner = core[n_open: len(core) - n_close].strip()
        m = re.match(r"^(.*?):\s*[-+]?[\d.]+\s*$", inner)
        if m:
            inner_core = m.group(1).strip()
            weight = inner[len(inner_core):]
            return core[:n_open], inner_core, weight + core[len(core) - n_close:]
        return core[:n_open], inner, core[len(core) - n_close:]
    return "", core, ""


# ---------- 进程级单例 ----------
_LOCK = threading.Lock()
_INSTANCE = None
_FAILED = False


def get(data_dir: str = DEFAULT_DATA_DIR):
    """懒加载单例；数据缺失/环境异常时返回 None，调用方必须回退原文。"""
    global _INSTANCE, _FAILED
    if _INSTANCE is not None:
        return _INSTANCE
    if _FAILED:
        return None
    with _LOCK:
        if _INSTANCE is None and not _FAILED:
            try:
                _INSTANCE = TagDict(data_dir)
            except Exception:
                _FAILED = True
                return None
    return _INSTANCE


def normalize_prompt(text: str, data_dir: str = DEFAULT_DATA_DIR) -> str:
    d = get(data_dir)
    if d is None:
        return text
    try:
        out = d.normalize_prompt(text)
        # 出图前顺手补角色外观特征（只补提示词里没有的）
        return d.fill_character_traits(out)
    except Exception:
        return text


def rewrite_chinese_names(text: str, data_dir: str = DEFAULT_DATA_DIR, report: list = None) -> str:
    """中文名补 tag 的模块级入口；词典缺失/异常时回退原文。"""
    d = get(data_dir)
    if d is None:
        return text
    try:
        return d.rewrite_chinese_names(text, report)
    except Exception:
        return text


def tags_to_prose(tags, count: int = 1, gender: str = "auto",
                  include_scene: bool = True, allow_plain: bool = True,
                  data_dir: str = DEFAULT_DATA_DIR, report: dict = None) -> str:
    d = get(data_dir)
    if d is None:
        return ""
    try:
        return d.tags_to_prose(tags, count=count, gender=gender, include_scene=include_scene,
                               allow_plain=allow_plain, report=report)
    except Exception:
        return ""


# ---------- 自测 ----------
if __name__ == "__main__":
    import sys
    import time

    t0 = time.time()
    d = get()
    print("load %.2fs" % (time.time() - t0), "| canonical=%d aliases=%d phrases=%d chars=%d traits_chars=%d" % (
        len(d._canonical), len(d._aliases), len(d._phrases), len(d._characters), len(d._traits)))

    samples = [
        "1girl, solo, qipao, China Dress, long hair, looking_at_viewer, black hair, standing by the sea at sunset, wind blowing through her hair, warm golden light",
        "((cheongsam:1.2)), long_hair, smile, (looking at viewer:1.1), a girl sitting on a bench in the park with soft afternoon light",
        "1girl, hatsune_miku, pigtails, aqua eyes, school uniform, sitting, hand_on_own_hip",
        "an anime girl with silver hair and red eyes, wearing a white dress, floating in the night sky",
    ]
    for s in samples:
        rep = []
        out = d.normalize_prompt(s, rep)
        print("\nIN :", s)
        print("OUT:", out)
        print("changed:", rep)

    print("\n=== to_prose ===")
    for tags, cnt in [
        ("1girl, solo, cowboy_shot, looking_at_viewer, hand_on_own_hip, dappled_sunlight", 1),
        ("1boy, solo, wariza, smile, blue_sky, open_mouth", 1),
        ("1girl, 1boy, looking_at_viewer", 2),
        ("1girl, hatsune_miku, twintails, aqua_hair", 1),
    ]:
        rep = {}
        p = d.tags_to_prose(tags, count=cnt, report=rep)
        print(f"[{tags}] -> {p}")
        print("   leftover:", rep.get("leftover"))
    print("\n=== character_traits ===")
    print("hatsune_miku:", d.character_traits("hatsune_miku", top_n=8, min_share=0.25))
    print("kamado_tanjirou:", d.character_traits("kamado_tanjirou", top_n=10, min_share=0.25))
    print("tag_info(qipao):", d.tag_info("qipao"))
    print("tag_info(cheongsam):", d.tag_info("cheongsam"))
    print("unknown:", d.canonical("silver flowing hair"))
    sys.exit(0)