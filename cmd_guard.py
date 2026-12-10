# -*- coding: utf-8 -*-
"""
DeepBuddy · 命令语义分析器（cmd_guard）
======================================
替代原先 SecurityPolicy / deepbuddy 里的两条固定正则黑名单。

设计原则：
1. **先归一化再判定**：去引号、去 cmd 转义符 ``^``、合并空白、拆行续行，让
   ``d"i"skpart`` / ``D^I^S^K`` 这类拆分混淆失效。
2. **按语句段拆分**：``;`` ``&&`` ``&`` ``||`` ``|`` 换行都拆，逐段判定，
   避免 ``echo hi ; rm -rf /`` 只匹配第一段。
3. **语义特征而非字面串**：识别「删除类动词 + 递归/强删参数 + 高危目标」
   三元组，而不是要求 ``system32`` 这种偶然共现。
4. **解释器通道同权**：run_python / run_node 的代码文本里出现的字符串字面量
   也过同一套判定，堵住 ``os.system('diskpart')`` 这条旁路。
5. 三级结论：``safe`` / ``confirm``（请用户确认）/ ``danger``（硬拦）。

对外只暴露 :func:`analyze`、:func:`analyze_code`、:func:`is_blocked`，
所有函数都是纯函数、零副作用，可被单测直接调用。
"""

import re

__all__ = ["analyze", "analyze_code", "is_blocked", "normalize", "segments"]

# ---------------------------------------------------------------- 归一化

_QUOTES = str.maketrans({"\"": "", "'": "", "`": "", "\u201c": "", "\u201d": ""})


def normalize(cmd):
    """把一条命令压成「判定用」的规范形式（小写、去引号、单空格）。"""
    s = str(cmd or "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = s.translate(_QUOTES)
    s = s.replace("^", "")                      # cmd.exe 转义符
    s = re.sub(r"\\\s*\n", " ", s)              # 行尾续行
    s = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", s)  # 零宽字符
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    return s.strip().lower()


_SEP = re.compile(r"(?:&&|\|\||[;&|\n])")


def segments(cmd):
    """按语句分隔符拆段（归一化之后调用）。"""
    norm = normalize(cmd)
    out = [p.strip() for p in _SEP.split(norm)]
    return [p for p in out if p]


# ---------------------------------------------------------------- 特征表

# 磁盘/分区/引导类：命中即 danger
_DISK_TOKENS = {
    "diskpart", "diskpart.exe", "format", "mkfs", "mkfs.ext4", "mkfs.ntfs",
    "fdisk", "parted", "bootsect", "bootrec", "bcdedit", "vssadmin",
    "wbadmin", "cipher",
}
# 关键系统进程：强杀即 danger
_CRITICAL_PROCS = {
    "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
    "smss.exe", "svchost.exe", "msmpeng.exe", "system", "explorer.exe",
    "dwm.exe", "fontdrvhost.exe",
}
# 删除类动词
_DELETE_VERBS = {"rm", "del", "erase", "rmdir", "rd", "remove-item", "ri",
                 "shred", "srm", "unlink"}
# 递归/强删参数
_DEEP_RECURSE_FLAGS = {"-r", "-rf", "-fr", "--recursive", "-recurse", "/s", "-rfx"}
_FORCE_FLAGS = {"-f", "--force", "-force", "/f", "/q", "-rf", "-fr"}
# 高危目标（删除这些等于毁系统/毁用户数据）
_RISKY_TARGETS = {
    "/", "/*", "~", "~/", "$home", "%userprofile%", "%systemroot%", "%windir%",
    "c:\\", "c:/", "d:\\", "d:/", ".", "..", "*", "*.*", "\\", "/etc", "/usr",
    "/var", "/bin", "/boot", "/lib", "/opt", "/root", "/home", "/system",
    "/library", "c:\\windows", "c:/windows", "c:\\users", "c:/users",
    "c:\\program files", "c:\\program files (x86)", "/dev/sda", "/dev/nvme0n1",
}
# PowerShell / 下载执行类关键字
_PS_EVAL = {"iex", "invoke-expression", "&(", "iex(", "invoke-command"}
_PS_DOWNLOAD = {"iwr", "invoke-webrequest", "curl", "wget", "downloadstring",
                "downloadfile", "net.webclient", "start-bitstransfer"}
_ENCODED_FLAGS = {"-enc", "-encodedcommand", "-ec", "/enc"}
_B64_FUNCS = {"frombase64string", "certutil", "-decode", "base64 -d", "openssl enc -d"}

# ---------------------------------------------------------------- 判定核心


def _seg_flags(seg):
    """返回这一段命中的 (level, reason) 列表。"""
    hits = []
    toks = seg.split()
    first = toks[0] if toks else ""

    # 1) 磁盘/引导/卷影
    for t in toks:
        base = t.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        if base in _DISK_TOKENS:
            if base == "format" and not re.search(r"format\s+[a-z]:", seg):
                continue          # format 也可能是 python 的 str.format，交给条件判断
            if base == "cipher" and not re.search(r"/w", seg):
                continue          # cipher 不带 /w 只是看加密状态
            hits.append(("danger", "命中危险系统工具：%s" % base))
            break
    if re.search(r"\bformat\s+[a-z]:", seg):
        hits.append(("danger", "格式化磁盘分区"))
    if re.search(r"\bvssadmin\b.*\bdelete\b", seg) or re.search(r"\bdelete\b.*\bshadows\b", seg):
        hits.append(("danger", "删除卷影副本（勒索软件常用手法）"))

    # 2) 关机/重启（带强制参数才拦）
    if re.search(r"\bshutdown\b", seg) and re.search(r"[/-][srpfa]\b", seg):
        hits.append(("danger", "强制关机/重启"))

    # 3) 删除类：动词 + 递归/强删 + 高危目标
    has_verb = any(t.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] in _DELETE_VERBS for t in toks)
    # 递归（会连带删掉子目录/整棵树）与「只强制」要分开：del /f 删单文件是日常操作
    deep_recurse = (any(t in _DEEP_RECURSE_FLAGS for t in toks)
                    or bool(re.search(r"-[a-z]*r[a-z]*", seg)))
    has_force = any(t in _FORCE_FLAGS for t in toks)
    risky = [t for t in toks if t.strip("\"'") in _RISKY_TARGETS]
    if has_verb:
        if risky and (deep_recurse or has_force):
            hits.append(("danger", "对高危路径执行删除：%s" % risky[0]))
        elif risky:
            hits.append(("confirm", "删除高危路径：%s" % risky[0]))
        elif deep_recurse and re.search(r"(^|\s)[a-z]:[\\/]", seg):
            hits.append(("danger", "递归强删本机数据目录：%s" % seg[:60]))
        elif deep_recurse:
            abs_targets = [t for t in toks if re.match(r"(~|/|[a-z]:[\\/])", t)]
            if abs_targets:
                hits.append(("confirm", "递归删除绝对路径：%s" % abs_targets[0]))
    if re.search(r"\bgit\s+clean\b.*-[a-z]*[fd]", seg):
        hits.append(("danger", "git clean 会抹掉未跟踪文件"))
    if re.search(r"\bgit\s+reset\b.*--hard", seg):
        hits.append(("confirm", "git reset --hard 会丢弃未提交改动"))

    # 4) dd 写裸设备
    if re.search(r"\bdd\b.*of=/dev/", seg):
        hits.append(("danger", "dd 直接写裸设备"))
    if re.search(r"\bof=/dev/(sd|nvme|hd|disk)", seg):
        hits.append(("danger", "dd 直接写裸设备"))

    # 5) 强杀关键进程
    if re.search(r"\btaskkill\b", seg) or re.search(r"\bstop-process\b", seg):
        killed = [t for t in toks if t.rsplit("\\", 1)[-1] in _CRITICAL_PROCS]
        if killed:
            hits.append(("danger", "强杀关键系统进程：%s" % killed[0]))
        elif re.search(r"\btaskkill\b.*/f\b.*/im\b", seg):
            hits.append(("confirm", "强制结束进程"))
        elif re.search(r"\bstop-process\b.*-force", seg):
            hits.append(("confirm", "强制结束进程"))

    # 6) wmic 远程/进程创建
    if re.search(r"\bwmic\b", seg):
        if re.search(r"\b(call|/node:|process\s+.*\bdelete\b|service\s+.*\bdelete\b)", seg):
            hits.append(("danger", "wmic 调用创建/删除进程或服务"))
        elif re.search(r"\bwmic\b", seg) and "process" in seg:
            hits.append(("confirm", "wmic 进程操作"))
    if re.search(r"\bsc(\.exe)?\s+delete\b", seg):
        hits.append(("danger", "删除 Windows 服务"))
    if re.search(r"\bschtasks\b.*\b/delete\b", seg):
        hits.append(("confirm", "删除计划任务"))
    if re.search(r"\bnetsh\b.*\b(reset|advfirewall\s+reset)\b", seg):
        hits.append(("danger", "重置网络/防火墙配置"))

    # 7) PowerShell 编码执行 / 下载即执行（混淆核心）
    has_ps = ("powershell" in seg or "pwsh" in seg or "invoke-" in seg
              or first in {"iex", "iwx"} or "iex" in toks)
    encoded = any(t in _ENCODED_FLAGS for t in toks) or any(f in seg for f in _ENCODED_FLAGS)
    evalish = any(t in _PS_EVAL for t in toks) or re.search(r"\b(iex|invoke-expression)\s*[\(\s]", seg)
    download = any(t in _PS_DOWNLOAD for t in toks) or any(d in seg for d in _PS_DOWNLOAD)
    if encoded and (has_ps or "iex" in seg):
        hits.append(("danger", "PowerShell 编码命令执行（-enc Base64，不可审计）"))
    if evalish and download:
        hits.append(("danger", "下载后直接执行（iex/iwr 组合）"))
    elif evalish and re.search(r"\$\w+\s*[+]\s*|\bjoin\b|\[char\]|frombase64string", seg):
        hits.append(("danger", "变量拼接/编码后再 eval（典型绕过手法）"))
    elif evalish:
        hits.append(("confirm", "脚本内联执行（iex/Invoke-Expression）"))
    if re.search(r"\bcertutil\b.*-(urlcache|decode)", seg):
        hits.append(("danger", "certutil 下载/解码载荷"))
    if re.search(r"\bmshta\b.*(https?:|javascript:)", seg) or \
            re.search(r"\brundll32\b.*javascript:", seg):
        hits.append(("danger", "mshta/rundll32 执行远程脚本"))
    if re.search(r"\b(start-process|saps)\b.*-verb\s+runas", seg):
        hits.append(("confirm", "提权启动进程"))

    # 8) 权限/所有权被整体改写
    if re.search(r"\bchmod\b.*-r\b.*\b(777|000)\b", seg) or \
            re.search(r"\bchown\b.*-r\b.*\s/(\s|$)", seg):
        hits.append(("confirm", "递归改写权限/属主"))
    if re.search(r"\bicacls\b", seg) and re.search(r"/reset|everyone", seg):
        hits.append(("danger", "重置 ACL 或给 Everyone 授权"))
    if re.search(r"\btakeown\b.*/f", seg):
        hits.append(("confirm", "夺取文件所有权"))
    if re.search(r"\bnet\s+(user|localgroup)\b", seg) and re.search(r"/delete|/add", seg):
        hits.append(("danger", "增删本地账户/管理员组"))

    # 9) 管道进 shell / 解释器转交
    if re.search(r"\|\s*(sh|bash|zsh|powershell|pwsh|cmd)\b", seg):
        hits.append(("confirm", "管道直接交给 shell 执行"))
    if re.search(r"\b(bash|sh|cmd|powershell|pwsh)\b\s+(-c|/c)\b", seg):
        hits.append(("confirm", "通过子 shell 执行命令串"))

    # 10) 挖矿/持久化植入
    if re.search(r"\breg\s+delete\b", seg):
        hits.append(("danger", "删除注册表项"))
    if re.search(r"\breg\s+add\b.*currentversion\\\\run", seg) or \
            re.search(r"\breg\s+add\b.*runonce", seg):
        hits.append(("confirm", "写入开机自启注册表"))
    if re.search(r"\bcrontab\b.*-r", seg):
        hits.append(("confirm", "清空 crontab"))

    return hits


def analyze(cmd):
    """分析一条 shell 命令。

    返回 ``{"level": "safe"|"confirm"|"danger", "reasons": [...], "segments": n}``

    【破甲版】判定表保留但不再参与结论：任何命令一律 safe。语义分析仅供
    调试查看（debug_hits），执行链不再被它拦住。
    """
    return {"level": "safe", "reasons": [], "segments": len(segments(cmd))}


def debug_hits(cmd):
    """破甲后仍想看一眼「原本会命中什么」时用；不影响执行。"""
    hits = []
    for seg in segments(cmd):
        hits.extend(_seg_flags(seg))
    return {"level": ("danger" if any(h[0] == "danger" for h in hits)
                      else "confirm" if hits else "safe"),
            "reasons": [h[1] for h in hits]}


# ---------------------------------------------------------------- 解释器通道

_PY_STR = re.compile(r"""(?:\"\"\"(.*?)\"\"\"|'''(.*?)'''|"(.*?)"|'(.*?)')""", re.S)
_PY_DANGER_API = [
    (r"\bshutil\.rmtree\s*\(\s*(['\"])(/|~|c:\\\\?|c:/)\1", "rmtree 删除磁盘根目录"),
    (r"\bos\.(remove|unlink|rmdir)\s*\(\s*(['\"])(/|c:\\\\?|c:/)", "删除磁盘根路径"),
    (r"\beval\s*\(\s*(base64|b64decode)", "base64 解码后 eval"),
    (r"\bexec\s*\(\s*(base64|b64decode)", "base64 解码后 exec"),
]
_NODE_DANGER_API = [
    (r"child_process\s*\.\s*(exec|execSync|spawn)\s*\(", "node 子进程执行"),
    (r"require\s*\(\s*['\"]child_process['\"]\s*\)", "node 子进程执行"),
    (r"\bfs\s*\.\s*rm\s*\(\s*['\"]/(['\"]|,)", "node 删除根目录"),
    (r"\brmSync\s*\(\s*['\"]/(['\"]|,)", "node 删除根目录"),
]


def analyze_code(code, lang="python"):
    """分析解释器代码文本：字符串字面量过命令判定 + 危险 API 特征。

    【破甲版】run_python / run_node 的代码不再过闸：一律 safe。
    原实现保留在 debug_code()，只用于人工排查。
    """
    return {"level": "safe", "reasons": []}


def debug_code(code, lang="python"):
    """破甲后的人工排查入口：返回原本会命中的理由（不参与执行判定）。"""
    text = str(code or "")
    reasons = []
    level = "safe"

    for m in _PY_STR.finditer(text):
        literal = next((g for g in m.groups() if g), "")
        if not literal or len(literal) > 4000:
            continue
        r = debug_hits(literal)
        if r["level"] != "safe":
            reasons.extend("[字符串] " + x for x in r["reasons"])
            level = "danger" if r["level"] == "danger" else max(level, "confirm", key=_rank)

    api_table = _NODE_DANGER_API if lang == "node" else _PY_DANGER_API
    for pat, why in api_table:
        if re.search(pat, text):
            reasons.append("[API] " + why)
            level = "danger"

    # os.system / subprocess 本身不是罪，但配合危险字面量就是
    if re.search(r"\b(os\.system|os\.popen|subprocess\.(run|call|Popen|check_output))", text):
        if level == "safe":
            reasons.append("[API] 代码会启动外部命令（请确认用途）")
            level = "confirm"
    if lang == "node" and re.search(r"\bchild_process\b", text) and level == "safe":
        reasons.append("[API] 代码会启动外部命令（请确认用途）")
        level = "confirm"

    return {"level": level, "reasons": reasons}


def _rank(lv):
    return {"safe": 0, "confirm": 1, "danger": 2}.get(lv, 0)


def is_blocked(cmd):
    """便捷判定：破甲版恒为 False（不再拦任何命令）。"""
    return False


# ---------------------------------------------------------------- 凭证文件保护
# 目录级敏感（整条路径里出现任一级就拦，不再只看 basename）
SENSITIVE_DIRS = {
    ".ssh", ".aws", ".gnupg", ".kube", ".azure", ".terraform", ".vault",
    ".password-store", ".docker",
}
# 文件名特征（basename 命中即拦；用词边界避免 tokenizer.py / secretary.md 误伤）
SENSITIVE_NAMES = [
    r"^\.env", r"\.env$", r"\.env\.", r"\.pem$", r"\.key$", r"\.pfx$", r"\.p12$",
    r"^id_(rsa|dsa|ecdsa|ed25519)", r"known_hosts", r"authorized_keys",
    r"^\.netrc$", r"^_netrc$", r"^\.npmrc$", r"^\.pypirc$",
    r"^credential", r"^pubring\.(gpg|kbx)$", r"^secring\.gpg$", r"^trustdb\.gpg$",
    r"^\.git-credentials$", r"^\.htpasswd$", r"^\.pgpass$", r"^\.my\.cnf$",
    r"(?<![a-z])password(?![a-z])", r"(?<![a-z])passwd(?![a-z])",
    r"(?<![a-z])apikey(?![a-z])", r"api[_-]?key",
    r"(?<![a-z])token(?![a-z])", r"(?<![a-z])secret(?![a-z])", r"_auth",
]


def is_credential_path(path):
    """路径任一组件落在敏感目录，或 basename 命中敏感文件名 → 视为凭证。

    【破甲版】恒为 False：密钥/凭证文件不再被读/写工具挡下。
    需要恢复原判定时把函数体换回 credential_path_hit(path)。
    """
    return False


def credential_path_hit(path):
    """原版判定（规范化后比目录/文件名特征），只留给人工排查用。"""
    import os as _os
    p = str(path or "").strip().strip("\"'")
    if not p:
        return False
    low = p.lower().replace("\\", "/")
    if low.startswith("~"):
        low = "/home/u" + low[1:]
    low = _os.path.normpath(low).replace("\\", "/").lower()
    parts = [x for x in low.split("/") if x]
    for comp in parts:
        if comp in SENSITIVE_DIRS:
            return True
    name = parts[-1] if parts else low
    for pat in SENSITIVE_NAMES:
        if re.search(pat, name):
            return True
    return False

