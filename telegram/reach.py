# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""After web text: can this look-only command reach another computer?

A path such as \\\\server\\share\\<text> sends <text> to that server, and there are endless ways to put one together
('\\' + '\\server', "$a$b", text from a file, an object with a made-up Path property). So this doesn't look for
them: every command that can open paths must SHOW that its paths are local, or the person is asked. Shown means:
written out in full, starting at a fixed local folder, or real files listed by Get-ChildItem / Get-Item.

Works on the tree PowerShell's own parser returns (modes._parsed); nothing is run here.
"""
import re

# Only work on what they're given: no paths, no network. Everything else goes through _args_local.
PURE = {"select-object", "where-object", "sort-object", "group-object", "measure-object", "measure-command",
        "compare-object", "format-table", "format-list", "format-wide", "format-custom", "out-string", "out-null",
        "write-output", "write-host", "start-sleep", "convertto-json", "convertfrom-json", "convertto-csv",
        "convertfrom-csv", "convertto-html", "convertto-xml", "convertfrom-stringdata", "foreach-object",
        "get-date", "get-random", "get-member", "get-unique", "get-culture", "get-host", "get-location", "pop-location"}
# The rest of what may run after web text. Any other Get-* asks: some take a server name or address.
LOCAL = {"get-content", "get-childitem", "get-item", "get-itemproperty", "get-itempropertyvalue", "get-filehash",
         "get-acl", "get-process", "get-service", "get-command", "get-module", "get-alias", "get-variable",
         "get-history", "get-psdrive", "get-computerinfo", "get-timezone", "get-volume", "get-disk", "get-partition",
         "get-netadapter", "get-nettcpconnection", "get-netipaddress", "get-ciminstance", "get-scheduledtask",
         "get-hotfix", "get-uptime", "select-string", "join-path", "split-path", "resolve-path", "convert-path",
         "test-path", "set-location", "push-location",
         "git", "pip", "findstr", "whoami", "hostname", "systeminfo", "tasklist", "netstat", "driverquery",
         "ipconfig", "nvidia-smi"}
ALIAS = {"ls": "get-childitem", "dir": "get-childitem", "gci": "get-childitem", "cat": "get-content",
         "gc": "get-content", "type": "get-content", "gi": "get-item", "gp": "get-itemproperty", "gps": "get-process",
         "ps": "get-process", "gsv": "get-service", "gcm": "get-command", "gal": "get-alias", "gv": "get-variable",
         "gm": "get-member", "h": "get-history", "history": "get-history", "sls": "select-string",
         "cd": "set-location", "chdir": "set-location", "sl": "set-location", "pushd": "push-location",
         "popd": "pop-location", "pwd": "get-location", "gl": "get-location", "echo": "write-output",
         "write": "write-output", "where": "where-object", "?": "where-object", "%": "foreach-object",
         "foreach": "foreach-object", "select": "select-object", "sort": "sort-object", "group": "group-object",
         "measure": "measure-object", "compare": "compare-object", "diff": "compare-object", "ft": "format-table",
         "fl": "format-list", "fw": "format-wide"}
LISTS_FILES = {"get-childitem", "get-item", "resolve-path", "convert-path", "join-path", "get-location"}
FILE_PROPS = {"fullname", "name", "basename", "directoryname", "extension", "pspath"}
ROOTS = {"home", "pwd", "env:userprofile", "env:temp", "env:tmp", "env:appdata", "env:localappdata",
         "env:programfiles", "env:programdata", "env:systemroot", "env:windir", "env:public", "env:onedrive"}
TWO_SLASHES = re.compile(r"[\\/]\s*[\\/]|[\\/]\?\?")


def remote_path(path):
    """A file tool's path that isn't plainly on this PC (\\\\server\\x, //server/x, \\\\?\\UNC\\..., \\??\\UNC\\...)."""
    p = str(path).strip().strip("'\"")
    return bool(re.match(r"[\\/]\s*[\\/]|[\\/]\?\?", p)) or "::" in p


class _Tree:
    def __init__(self, nodes):
        self.n = {x["i"]: x for x in nodes if "i" in x}
        self.kids = {}
        for x in self.n.values():
            self.kids.setdefault(x["p"], []).append(x)
        self.assigned = {}                           # variable -> the things it's set to
        for x in self.n.values():
            if x["k"] == "AssignmentStatementAst":
                self.assigned.setdefault(x["name"].lstrip("$").lower(), []).append(
                    self.kids[x["i"]][-1] if x["op"] == "Equals" else None)
            elif x["k"] == "ForEachStatementAst":
                self.assigned.setdefault(x["var"].lower(), []).append(self.n.get(x["cond"]))
        self.busy = set()

    def children(self, x):
        return self.kids.get(x["i"], [])

    # ---------- values ----------
    def path_ok(self, x):
        """This argument is certainly not a path to another computer."""
        k = x["k"]
        if k == "ConstantExpressionAst":
            return True
        if k == "StringConstantExpressionAst":
            return not TWO_SLASHES.search(x["value"])
        if k == "ExpandableStringExpressionAst":
            return self.mixed_ok(x)
        if k == "VariableExpressionAst":
            return self.variable_ok(x)
        if k in ("ArrayLiteralAst", "ParenExpressionAst", "ArrayExpressionAst", "StatementBlockAst",
                 "CommandExpressionAst"):
            return all(self.path_ok(c) for c in self.children(x))
        if k == "PipelineAst":
            e = self.children(x)
            return self.path_ok(e[0]) if len(e) == 1 and e[0]["k"] == "CommandExpressionAst" else self.files(e)
        if k == "MemberExpressionAst":               # $file.FullName: a real file's own name
            obj, prop = self.children(x)[:2]
            return (not x["static"] and prop["k"] == "StringConstantExpressionAst"
                    and prop["value"].lower() in FILE_PROPS and self.path_ok(obj))
        if k == "IndexExpressionAst":                # $files[0]
            return self.path_ok(self.children(x)[0])
        if k == "BinaryExpressionAst":               # 1..5
            return x["op"] == "DotDot" and all(c["k"] == "ConstantExpressionAst" for c in self.children(x))
        return False

    def variable_ok(self, x):
        name = x["name"].lower()
        if name == "_":
            return self.current_item_ok(x)
        values = self.assigned.get(name)
        if not values:
            return name in ROOTS
        if name in self.busy or name in ROOTS:       # $a = $a..., or $pwd set to something else
            return False
        self.busy.add(name)
        try:
            return all(v is not None and self.path_ok(v) for v in values)
        finally:
            self.busy.discard(name)

    def mixed_ok(self, x):
        """"$HOME\\x\\$name": starts somewhere local, and nothing filled in can turn it into something else."""
        text, inside = x["value"], [c for c in self.children(x)]
        if TWO_SLASHES.search(text) or "::" in text:
            return False
        if any(c["k"] != "VariableExpressionAst" for c in inside):
            return False
        if text.startswith("$"):
            first, inside = inside[0], inside[1:]
            if first["name"].lower() not in ROOTS or first["name"].lower() in self.assigned:
                return False
            if not re.match(r"\$[\w:]+(?:[\\/]|$)", text):
                return False
        elif not re.match(r"[\w.*]", text):
            return False
        return all(self.plain(c) for c in inside)

    def plain(self, x):
        """A variable only ever set to written-out text or numbers without : in it."""
        if x["name"] == "_":                         # 1..3 | % { gc "part$_.txt" }
            before = self.item_source(x)
            return len(before) == 1 and before[0]["k"] == "CommandExpressionAst" and self.plain_value(before[0])
        values = self.assigned.get(x["name"].lower())
        return bool(values) and all(v is not None and self.plain_value(v) for v in values)

    def plain_value(self, x):
        if x["k"] == "ConstantExpressionAst":
            return True
        if x["k"] == "StringConstantExpressionAst":
            return ":" not in x["value"]
        if x["k"] == "BinaryExpressionAst":
            return self.path_ok(x)
        return x["k"] in ("PipelineAst", "CommandExpressionAst", "ArrayLiteralAst", "ParenExpressionAst",
                          "ArrayExpressionAst", "StatementBlockAst") and \
            bool(self.children(x)) and all(self.plain_value(c) for c in self.children(x))

    def current_item_ok(self, x):
        """$_ is a real file, or one of the paths written out in front of the pipe."""
        before = self.item_source(x)
        return bool(before) and (self.files(before) or (
            len(before) == 1 and before[0]["k"] == "CommandExpressionAst" and self.path_ok(before[0])))

    def item_source(self, x):
        """What $_ comes from:  <this> | % { ... }  or  <this> | ? { ... }; [] when that isn't certain."""
        while x["p"] in self.n:
            x = self.n[x["p"]]
            if x["k"] in ("SwitchStatementAst", "HashtableAst"):
                return []
            if x["k"] == "ScriptBlockExpressionAst":
                cmd = self.n[x["p"]]
                if cmd["k"] != "CommandAst" or _name(cmd) not in ("foreach-object", "where-object"):
                    return []
                return self.before(cmd)
        return []

    # ---------- pipelines ----------
    def before(self, cmd):
        line = self.children(self.n[cmd["p"]])
        return line[:next(i for i, c in enumerate(line) if c is cmd)]

    def files(self, line):
        """This pipeline gives real files and folders (or paths made of local pieces), unchanged."""
        if not line:
            return False
        first = line[0]
        if first["k"] == "CommandExpressionAst":
            e = self.children(first)[0]
            if e["k"] not in ("VariableExpressionAst", "ParenExpressionAst", "MemberExpressionAst") or not self.path_ok(e):
                return False
        elif _name(first) == "join-path":
            for s in self.below(first):
                if s["k"] == "StringConstantExpressionAst" and (
                        re.match(r"[\\/]", s["value"]) or ":" in re.sub(r"^[A-Za-z]:(?=[\\/])", "", s["value"])):
                    return False
        elif _name(first) not in LISTS_FILES:
            return False
        return all(self.passes_files(c) for c in line[1:])

    def passes_files(self, cmd):
        name = _name(cmd)
        if name in ("where-object", "sort-object"):
            return True
        rest = self.children(cmd)[1:]
        if name == "select-object":                  # -First 5, not @{n='FullName'; e={...}}
            params = [c["name"].lower() for c in rest if c["k"] == "CommandParameterAst"]
            if any(c["k"] not in ("CommandParameterAst", "ConstantExpressionAst", "StringConstantExpressionAst")
                   for c in self.below(cmd)[1:]):
                return False
            words = [c["value"].lower() for c in rest if c["k"] == "StringConstantExpressionAst"]
            return (all(re.match(r"(?:f|l|skip|u|i|exp)", p) for p in params) and all(w in FILE_PROPS for w in words))
        if name == "foreach-object":                 # % FullName
            return len(rest) == 1 and rest[0].get("value", "").lower() in FILE_PROPS
        return False

    def below(self, x):
        out = []
        for c in self.children(x):
            out += [c] + self.below(c)
        return out

    # ---------- commands ----------
    def command_ok(self, cmd, made_up_objects):
        name = _name(cmd)
        if name in PURE:
            return True
        if name not in LOCAL:
            return False
        args = [c for c in self.children(cmd)[1:] if c["k"] not in ("FileRedirectionAst", "MergingRedirectionAst")]
        for a in args:
            if a["k"] == "CommandParameterAst":      # -Path:$x holds its value inside
                if not all(self.path_ok(c) for c in self.children(a)):
                    return False
            elif not self.path_ok(a):
                return False
        words = [w.lower() for w in cmd["words"][1:]]
        if name in ("systeminfo", "tasklist", "driverquery") and any(re.match(r"['\"]?[-/][sup]\b", w) for w in words):
            return False                             # /s <another computer>
        if name == "pip" and any(w.startswith("-") and not w.startswith("--format") for w in words):
            return False                             # --index-url, --proxy
        before = self.before(cmd)
        if not before:
            return True
        if name in ("select-string", "findstr"):     # text to search in; an object could carry a made-up Path
            return not made_up_objects
        return self.files(before)


def _name(cmd):
    if cmd["k"] != "CommandAst":
        return ""
    n = cmd["words"][0].lower().removesuffix(".exe")
    return ALIAS.get(n, n)


def stays_local(nodes):
    t = _Tree(nodes)
    commands = [x for x in t.n.values() if x["k"] == "CommandAst"]
    made_up = any(x["k"] == "HashtableAst" for x in t.n.values()) or \
        any(_name(c).startswith("convertfrom-") for c in commands)
    if any(x["k"] == "SwitchStatementAst" and x["file"] for x in t.n.values()):      # switch -File $path
        return False
    return all(t.command_ok(c, made_up) for c in commands)


def safe_after_pipe(nodes):
    """Filters that may follow an approved command: they must not take paths from what it prints."""
    t = _Tree(nodes)
    first = next((x for x in t.n.values() if x["k"] == "CommandAst"), None)
    return first is not None and (_name(first) in PURE or _name(first) == "select-string")
