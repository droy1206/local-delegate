# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""How much a super admin's chat asks before acting on the PC. Chosen per conversation (/new asks).

safe    every command and file change waits for a Run tap (the original behavior, and the default)
normal  like Claude's auto mode: looking around runs right away, anything that changes things asks.
        Decided by fixed rules, not by the model: a judge model would evict the one-slot server's prompt
        cache on every command, and could be talked into "allow" by the same web page that misled the model.
unsafe  nothing asks, with two guards against prompt injection and mistakes:
        - taint: once an answer has read text from outside (web search, pages, the browser, or a downloaded
          file, which Windows marks with a Zone.Identifier stream), the rest of that answer follows the normal
          rules. A web page can then still make the model look around, but not change anything unasked.
          Two things keep that from asking all day: a "stop asking about these pages" button (the person vouches
          for what was read so far; reading something new starts it again), and a command that was approved may
          run again in the same answer, also with a different read-only filter behind it (repeat_key).
        - ALWAYS_ASK: a short list of disk wipes, deleting whole drives/user folders, turning protections off,
          new users/services/scheduled tasks, uploads and hidden (-EncodedCommand) code asks even before that.
          A seatbelt, not a wall: a determined disguise gets past any list; the taint rule is the real guard.

The normal-mode rules only say yes when sure. Commands: every command in it (pipelines, ; and script blocks
included) must be on the read-only list below, with no redirection to files (2>&1 and 2>$null are fine), call
operator (&), .NET static calls (except a few text and math ones), method calls (except text ones like .Trim()),
or code inside strings ("$(...)"). Every yes is then confirmed by PowerShell's own parser, which describes the
command without running it (_parser_agrees): an unknown construct asks. Also refused, because each once got a change past these rules: here-strings and
curly quotes (PowerShell ends strings there, a simple parser doesn't), ForEach-Object with a method name
(ls | % Delete), setting $env: / alias: / function: or a property. After web content, every path must also be
shown to be on this PC (reach.py), in commands and in the file tools: a \\\\server path carries text to that server.
File writes: only new files in the user's own folders that can't run as code. Anything else asks.
"""
import base64
import functools
import json
import os
import re
import subprocess
import urllib.parse
from pathlib import Path

import reach

MODES = {
    "safe":   ("🛡", "Safe", "every command and file change waits for your Run tap"),
    "normal": ("⚖", "Normal", "looking around runs right away (listing, reading, searching, Get-… commands, "
                              "new files in your folders); changing, deleting, installing or anything unusual asks"),
    "unsafe": ("⚡", "Unsafe", "commands and file changes just run. Two exceptions: once I've read web pages "
                              "or downloaded files in an answer, changes ask again for the rest of it (so a page "
                              "can't trick me into acting), and a short list of drastic things always asks "
                              "(wiping disks, deleting whole folders, turning protections off, uploading data)"),
}

READ_ONLY = {
    # cmdlets (lowercase); every Get-* is read-only by PowerShell convention and allowed too
    "select-object", "select-string", "select-xml", "where-object", "foreach-object", "sort-object",
    "group-object", "measure-object", "measure-command", "compare-object", "format-table", "format-list",
    "format-wide", "format-custom", "out-string", "out-null", "write-output", "write-host", "join-path",
    "split-path", "resolve-path", "convert-path", "test-path", "test-connection", "test-netconnection",
    "test-json", "set-location", "push-location", "pop-location", "start-sleep", "convertto-json",
    "convertfrom-json", "convertto-csv", "convertfrom-csv", "convertto-html", "convertto-xml",
    "convertfrom-stringdata",
    # their aliases
    "ls", "dir", "gci", "cat", "gc", "type", "pwd", "gl", "echo", "write", "where", "?", "%", "foreach",
    "select", "sort", "measure", "group", "compare", "diff", "ft", "fl", "fw", "gm", "gps", "ps", "gsv", "gi",
    "gp", "gcm", "gal", "gv", "sls", "cd", "chdir", "sl", "pushd", "popd", "h", "history", "help", "man",
    # language keywords (their bodies are checked as separate pieces)
    "if", "elseif", "else", "foreach", "for", "while", "do", "until", "switch", "return", "break", "continue",
    # programs that only look
    "whoami", "hostname", "systeminfo", "tasklist", "findstr", "ping", "nslookup", "netstat", "driverquery",
    "tracert", "pathping",
}
_EACH_OK = {"-process", "-begin", "-end", "name", "fullname", "length", "basename", "extension", "directoryname",
            "lastwritetime", "line", "linenumber", "path", "value", "count", "id", "processname"}
NETWORK = {"ping", "nslookup", "tracert", "pathping", "test-connection", "test-netconnection"}   # can leak data
                                                                         # in a host name: not after web content
_P = r"(?:^|[\s;|&({])"                                                 # start of a command
_DRIVE_OR_PROFILE = (r"(?:['\"]?(?:[a-z]:\\?|[a-z]:\\(?:windows|users|program files[^\\'\"]*|programdata)"
                     r"(?:\\[^\\\s'\"]+)?\\?|~\\?|\$env:(?:userprofile|systemroot|windir|programfiles|"
                     r"programdata|homedrive|systemdrive)\\?|\$home\\?)['\"]?(?:\s|$|;|\|))")
ALWAYS_ASK = [   # (pattern, what it is) - checked on the raw command, case-insensitive
    (_P + r"(?:format-volume|clear-disk|initialize-disk|remove-partition|diskpart|format\s+[a-z]:|bcdedit|"
          r"cipher(?:\.exe)?\s+/w|vssadmin|wbadmin|reagentc|manage-bde|disable-bitlocker)", "disk or boot change"),
    (_P + r"(?:remove-item|rm|del|erase|rd|rmdir|ri)\b[^;|\n]*" + _DRIVE_OR_PROFILE, "deleting a drive or whole folder"),
    (r"(?:set|add)-mppreference|disable-windowsoptionalfeature|netsh\s+(?:adv)?firewall|set-netfirewallprofile|"
     r"set-executionpolicy|uninstall-windowsfeature", "turning a protection off"),
    (_P + r"(?:new-localuser|add-localgroupmember|net(?:\.exe)?\s+(?:user|localgroup)|schtasks|register-scheduledtask|"
          r"new-service|sc(?:\.exe)?\s+(?:create|config|delete)|set-service)", "new user, service or scheduled task"),
    (r"\breg(?:\.exe)?\s+(?:add|delete|import|load)|(?:set|new|remove)-itemproperty\s+[^;|]*hklm:", "system registry"),
    (_P + r"(?:stop-computer|restart-computer|shutdown(?:\.exe)?\s)", "shutting down"),
    (r"(?:invoke-webrequest|invoke-restmethod|iwr|irm|curl|wget)\b[^;|\n]*(?:-method\s+['\"]?(?:post|put|patch)|"
     r"-body\b|-infile\b|\s-d\s|--data|\s-f\s|--form|\s-t\s|--upload-file)|send-mailmessage|"
     r"\b(?:ftp|scp|sftp)(?:\.exe)?\s|uploadfile|uploadstring|uploaddata", "sending data off the PC"),
    (r"-(?:e|ec|enc|encodedcommand)\s+[a-z0-9+/=]{16,}|frombase64string", "hidden (encoded) code"),
    (r"(?:iex|invoke-expression)\b[^;\n]*(?:iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring|webclient)|"
     r"(?:iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring)[^;\n]*\|\s*(?:iex|invoke-expression)",
     "running code from the internet"),
]
SUBCOMMANDS = {   # programs where only some subcommands only look
    "git": {"status", "log", "diff", "show", "ls-files", "rev-parse", "blame", "describe", "shortlog"},
    "winget": {"list", "search", "show"},
    "pip": {"list", "show", "freeze"},
}
NO_AUTO_WRITE_EXT = {".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
                     ".library-ms", ".searchconnector-ms", ".search-ms", ".scf", ".theme", ".themepack", ".website",
                     ".settingcontent-ms", ".appref-ms", ".application",   # Explorer follows the paths in these
                     ".lnk", ".url", ".reg", ".exe", ".dll", ".scr", ".com", ".msi", ".hta", ".cpl"}
HOME = Path.home()


def label(mode):
    icon, name, _ = MODES.get(mode or "safe", MODES["safe"])
    return f"{icon} {name}"


def skip_asking(mode, kind, command="", path="", append=False, tainted=False):
    """(run without a Run tap?, why it asks anyway - for the prompt; "" when that's just the mode)."""
    if mode == "unsafe":
        if kind == "command":
            drastic = always_ask(command)
            if drastic:
                return False, f"Unsafe mode still asks for this: {drastic}."
        if not tainted:
            return True, ""
        if normal_ok(kind, command, path, append, tainted):
            return True, ""
        return False, ("Unsafe mode asks here because web pages or downloaded files were read in this answer "
                       "or the one before, and they could be trying to trick me.")
    if mode == "normal":
        return normal_ok(kind, command, path, append, tainted), ""
    return False, ""


def normal_ok(kind, command, path, append, tainted):
    if kind == "command":
        return read_only_command(command, network=not tainted)
    if kind == "write":
        return new_file_in_home(path, append)
    return False


def always_ask(command):
    """What drastic thing the command does, or "" (Unsafe mode asks for these regardless)."""
    for pattern, what in ALWAYS_ASK:
        if re.search(pattern, command or "", re.I):
            return what
    return ""


def carries_data(url):
    """Could this URL be smuggling text off the PC? Long values, encoded blobs, data in a host name."""
    u = urllib.parse.urlsplit(url if "://" in url else "https://" + url)
    host = u.hostname or ""
    values = [v for _, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True)]
    return (len(u.query) > 100 or any(len(v) >= 32 for v in values)
            or any(len(seg) >= 80 for seg in u.path.split("/"))
            or bool(re.search(r"[A-Za-z0-9+/_=%]{32,}", u.path + "?" + u.query + "#" + u.fragment))
            or len(host) > 70 or any(len(label) > 30 for label in host.split(".")))


def downloaded(path):
    """Windows' Mark of the Web: files from the internet carry a Zone.Identifier stream."""
    try:
        with open(str(path) + ":Zone.Identifier", "rb"):
            return True
    except OSError:
        return False


# ---------- commands ----------
_TEXT_METHODS = (r"\.(?:substring|split|trim|trimstart|trimend|tostring|contains|startswith|endswith|tolower|toupper|"
                 r"indexof|lastindexof|padleft|padright)(?=\()")   # not .Replace(): on a file object it replaces the file
_TEXT_STATICS = (r"(?<=\[regex\])::(?:match|matches|ismatch|split|replace|escape|unescape)\b|"
                 r"(?<=\[math\])::(?:round|floor|ceiling|truncate|min|max|abs|pow|sqrt)\b|"
                 r"(?<=\[string\])::(?:join|isnullorempty|isnullorwhitespace|format)\b")
_NULL_REDIRECT = r"(?<=\s)[\d*]?>(?:&1|\s*\$null)(?=[\s;|)}]|$)"
_REFUSED = [
    r"[>&`]|::|<#",                                  # redirect, call/background, escapes, .NET static call
    r"\.\s*[A-Za-z_]\w*\s*\(",                       # method call
    r"(?<!\.)\.\s*['$]",                            # $f.'Delete'(), $f.$m(): a method hidden in a string
    r"\.\w+\s*[-+*/%]?=(?!=)",                      # $f.Attributes = ...: changes the file
    r"\$env:[^;|\r\n]*=",                           # $env:PATH=..., $env:GIT_EXTERNAL_DIFF=...: changes what runs
    r"\$\{?\s*(?:alias|function|variable)\s*:",     # cat could become Remove-Item
    r"\$(?:psdefaultparametervalues|executioncontext)\b",
]


def _mask(cmd):
    """The command, same length, with string contents and comments blanked; None if a string runs code or
    where it ends isn't certain."""
    if (re.search("[\u2013-\u2015\u2018-\u201f]", cmd)   # curly quotes end strings too, long dashes are dashes
            or re.search(r"@['\"]|\$\{|--%", cmd)):        # here-strings, ${odd name}, "don't parse the rest"
        return None
    out, i, n = [], 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if ch in "'\"":
            j = i + 1
            while j < n:
                if cmd[j] == ch:
                    if j + 1 < n and cmd[j + 1] == ch:      # '' or "" inside a string is a quote
                        j += 2; continue
                    break
                j += 2 if ch == '"' and cmd[j] == "`" else 1
            if j >= n:                                   # unterminated: don't guess
                return None
            if ch == '"' and "$(" in cmd[i + 1:j]:       # "$(...)" runs code; "$x" only expands
                return None
            out.append("'" + "_" * (j - i - 1) + "'"); i = j + 1
        elif ch == "#" and (i == 0 or cmd[i - 1] in " \t\r\n;|{("):   # a comment only starts a token
            k = cmd.find("\n", i)
            k = n if k < 0 else k
            out.append(" " * (k - i)); i = k
        elif ch == "#" or (ord(ch) > 126):               # maybe a comment, maybe not; odd spaces and the like
            return None
        else:
            out.append(ch); i += 1
    return "".join(out)


def read_only_command(command, network=True):
    """The pattern check says a quick no; every yes must be confirmed by PowerShell's own parser."""
    return _looks_read_only(command, network) and _parser_agrees(command, network)


def _looks_read_only(command, network=True):
    text = _mask(command or "")
    if text is None or not text.strip():
        return False
    if not network and (re.search(r"[\\/]{2}[^\s\\/]", command)   # \\server\x: reaches that server
                        or re.search(r"\s-(?:comp\w*|cn|cim\w*)\b", text, re.I)):
        return False
    for harmless, blank in ((_NULL_REDIRECT, " "), (_TEXT_STATICS, " "), (_TEXT_METHODS, ";")):
        text = re.sub(harmless, lambda m: blank * len(m.group()), text, flags=re.I)
    if any(re.search(p, text, re.I) for p in _REFUSED):
        return False
    text = re.sub(r"(?<=[)\]}])(?:\.\w+)+", lambda m: " " * len(m.group()), text)   # (...).Length: reads a property
    return all(_read_only_piece(p, network) for p in re.split(r"[|;{}()\r\n]", text))


# PowerShell's parser describes the command without running it. The command travels in an environment variable,
# never as part of this script.
_PARSE = r"""
$ErrorActionPreference = 'Stop'
$code = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:BOT_PARSE))
$tok = $null; $err = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($code, [ref]$tok, [ref]$err)
$out = New-Object System.Collections.ArrayList
[void]$out.Add(@{k='errors'; n=$err.Count})
$all = @($ast.FindAll({$true}, $true)); $id = @{}; $n = 0
foreach ($x in $all) { $id[$x] = $n; $n++ }
foreach ($x in $all) {
  $k = $x.GetType().Name; $o = @{k=$k; i=$id[$x]; p=-1}
  if ($x.Parent -and $id.ContainsKey($x.Parent)) { $o.p = $id[$x.Parent] }
  switch ($k) {
    'CommandAst' { $o.op = "$($x.InvocationOperator)"; $o.first = $x.CommandElements[0].GetType().Name
                   $o.quoted = "$($x.CommandElements[0].StringConstantType)"
                   $o.words = @($x.CommandElements | ForEach-Object { $_.Extent.Text }) }
    'CommandParameterAst' { $o.name = $x.ParameterName }
    'FileRedirectionAst' { $o.to = $x.Location.Extent.Text }
    'InvokeMemberExpressionAst' { $o.static = $x.Static; $o.on = $x.Expression.Extent.Text
                                  $o.kind = $x.Member.GetType().Name; $o.name = $x.Member.Extent.Text }
    'TypeExpressionAst' { $o.type = $x.TypeName.FullName }
    'TypeConstraintAst' { $o.type = $x.TypeName.FullName }
    'BinaryExpressionAst' { $o.op = "$($x.Operator)"; $o.right = $x.Right.GetType().Name }
    'UnaryExpressionAst' { $o.op = "$($x.TokenKind)"; $o.child = $x.Child.GetType().Name }
    'MemberExpressionAst' { $o.static = $x.Static }
    'ForEachStatementAst' { $o.var = $x.Variable.VariablePath.UserPath; $o.cond = $id[$x.Condition] }
    'SwitchStatementAst' { $o.file = [bool]($x.Flags -band [System.Management.Automation.Language.SwitchFlags]::File) }
    'AssignmentStatementAst' { $o.op = "$($x.Operator)"; $o.left = $x.Left.GetType().Name; $o.name = $x.Left.Extent.Text }
    'VariableExpressionAst' { $o.name = $x.VariablePath.UserPath; $o.splat = $x.Splatted }
    'StringConstantExpressionAst' { $o.value = $x.Value }
    'ExpandableStringExpressionAst' { $o.value = $x.Value }
  }
  [void]$out.Add($o)
}
[Console]::Out.Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json @($out) -Depth 4 -Compress))))
"""
_NODES = {n + "Ast" for n in (   # everything else (functions, try, data, using, trap, classes, ...) asks
    "ScriptBlock NamedBlock StatementBlock Pipeline Command CommandExpression CommandParameter StringConstantExpression "
    "ExpandableStringExpression ConstantExpression VariableExpression MemberExpression InvokeMemberExpression "
    "IndexExpression BinaryExpression UnaryExpression ParenExpression SubExpression ArrayExpression ArrayLiteral "
    "Hashtable ScriptBlockExpression IfStatement ForEachStatement ForStatement WhileStatement DoWhileStatement "
    "DoUntilStatement SwitchStatement ReturnStatement BreakStatement ContinueStatement AssignmentStatement "
    "TypeExpression TypeConstraint ConvertExpression FileRedirection MergingRedirection").split()}
_TYPES = {"string", "int", "int32", "int64", "long", "double", "decimal", "bool", "datetime", "timespan", "regex",
          "math", "version", "guid", "array", "ordered", "pscustomobject", "hashtable"}   # casting a string to other
                                                     # types can act: [IO.StreamWriter]'C:\x' empties that file
_KEYWORDS = {"if", "elseif", "else", "for", "while", "do", "until", "switch", "return", "break", "continue"}
_CALLS = {"substring", "split", "trim", "trimstart", "trimend", "tostring", "contains", "startswith", "endswith",
          "tolower", "toupper", "indexof", "lastindexof", "padleft", "padright"}
_STATIC_CALLS = {"[regex]": {"match", "matches", "ismatch", "split", "replace", "escape", "unescape"},
                 "[math]": {"round", "floor", "ceiling", "truncate", "min", "max", "abs", "pow", "sqrt"},
                 "[string]": {"join", "isnullorempty", "isnullorwhitespace", "format"}}


@functools.lru_cache(maxsize=256)
def _parsed(command):
    if len(command) > 8000:
        return None
    env = dict(os.environ, BOT_PARSE=base64.b64encode(command.encode("utf-8")).decode("ascii"))
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PARSE], env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return json.loads(base64.b64decode(r.stdout, validate=False).decode("utf-8")) if r.returncode == 0 else None


def _parser_agrees(command, network=True):
    try:
        nodes = _parsed(command)
        return bool(nodes) and all(_node_ok(x, network) for x in nodes) and (network or reach.stays_local(nodes))
    except Exception:                                # noqa: BLE001 - no clear answer means: ask the person
        return False


def _node_ok(x, network):
    k = x["k"]
    if k == "errors":
        return x["n"] == 0
    if k not in _NODES:
        return False
    if k == "CommandAst":
        words = x["words"]
        name = words[0].lower().removesuffix(".exe")
        if x["op"] != "Unknown" or x["first"] != "StringConstantExpressionAst" or x["quoted"] != "BareWord":
            return False
        if not re.fullmatch(r"[a-z][a-z0-9-]*|[?%]", name) or name in _KEYWORDS:    # no paths: Get-x\..\evil.ps1
            return False
        if name == "foreach":                        # the alias; the keyword is a ForEachStatementAst
            name = "%"
        return _read_only_piece(" ".join([name] + ["{}" if w.startswith("{") else w for w in words[1:]
                                                   if not (name in ("%", "foreach-object") and w.startswith("{"))]), network)
    if k == "CommandParameterAst":
        n = x["name"].lower()
        if n == "-%" or re.match(r"(?:out|error|warning|information|pipeline)v|(?:ov|ev|wv|iv|pv)$", n):
            return False                             # -OutVariable and friends set variables by name
        return network or not re.match(r"comp|cn$|cim", n)
    if k == "FileRedirectionAst":
        return x["to"].lower() == "$null"
    if k == "InvokeMemberExpressionAst":
        name = x["name"].lower()
        if x["kind"] != "StringConstantExpressionAst":
            return False
        if x["static"]:
            return name in _STATIC_CALLS.get(x["on"].lower(), ())
        return name in _CALLS
    if k in ("TypeExpressionAst", "TypeConstraintAst"):
        return x["type"].lower() in _TYPES
    if k == "BinaryExpressionAst":
        return x["op"] != "As" or x["right"] == "TypeExpressionAst"
    if k == "UnaryExpressionAst":
        return not re.search("PlusPlus|MinusMinus", x["op"]) or x["child"] == "VariableExpressionAst"
    if k == "AssignmentStatementAst":                # plain variables only: not $f.X, $env:X, $a[0], [type]$x, $a,$b
        return x["left"] == "VariableExpressionAst" and bool(re.fullmatch(r"\$[A-Za-z_]\w*", x["name"]))
    if k == "VariableExpressionAst":
        return not x["splat"] and bool(re.fullmatch(r"(?:env:)?\w+|[?$^]", x["name"], re.I))
    return True


def repeat_key(command, network=True):
    """What identifies an approved command: all of it up to the read-only filters at the end, so
    `npx vitest run | Select-Object -Last 6` and `npx vitest run | Select-String FAIL` are the same one.
    None when that can't be told for sure."""
    text = _mask(command or "")
    if text is None:
        return None
    depth, cut = 0, len(command)
    for i, ch in enumerate(text):
        if ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth -= 1
        elif ch in "|;\n" and depth == 0 and read_only_command(command[i + 1:], network) and (
                ch != "|" or reach.safe_after_pipe(_parsed(command[i + 1:]))):
            cut = i; break
    return re.sub(r"\s+[\d*]?>(?:&1|\s*\$null)\s*$", "", command[:cut].rstrip()).strip() or None


def _read_only_piece(piece, network=True):
    p = piece.strip()
    if not p:
        return True
    m = re.match(r"^(\$?[\w:]+)\s*[-+*/]?=(?!=)\s*(.*)$", p, re.S)   # $x = ..., hashtable key = ...
    if m:
        return _read_only_piece(m.group(2), network)          # the right side runs, so it is checked too
    words = p.split()
    if p[0] in "$@'[!,-" or (p[0].isdigit() and re.fullmatch(r"[\d.,+\-*/%$'_]+(?:[kmgt]b)?(?:[,.].*)?", words[0], re.I)
                             and not re.match(r"\d+[a-z_]", re.sub(r"(?i)^([\d.]+)[kmgt]b\b", r"\1", words[0]), re.I)):
        return True                                  # a value or expression ($x -gt 1, -not ..., 1..3), not a
                                                     # command (7z is one); commands inside were split off above
    name = words[0].lower().removesuffix(".exe")
    if not network and (name in NETWORK or name == "winget" or
                        (name in ("tasklist", "systeminfo", "driverquery") and "/s" in p.lower())):
        return False
    if name in ("foreach-object", "%"):              # % { ... } and % Name; % Delete calls that method on each file
        return all(w.lower() in _EACH_OK for w in words[1:])
    if name.startswith("get-") or name in READ_ONLY:
        return True
    if name == "nvidia-smi":                         # -f writes a file, others change settings
        return all(re.match(r"(?:-l|-q|-i|\d+|--query-[\w-]+=.*|--format=.*|'.*)$", w, re.I | re.S) for w in words[1:])
    if name == "ipconfig":
        return all(w.lower() in ("/all", "-all") for w in words[1:])
    if name in SUBCOMMANDS:
        rest = words[1:]
        if name == "git":
            while len(rest) >= 2 and rest[0] == "-C":    # git -C <folder> status
                rest = rest[2:]
            if any(w.lower().startswith(("--output", "-o")) for w in rest):
                return False
        return bool(rest) and rest[0].lower() in SUBCOMMANDS[name]
    return False


# ---------- file writes ----------
def new_file_in_home(path, append):
    """A new file under the user's folder, not hidden, not AppData, not something that runs."""
    if append or not path or reach.remote_path(os.path.expandvars(path)):   # before anything touches the path
        return False
    try:
        f = Path(os.path.expandvars(os.path.expanduser(path)))
        f = (f if f.is_absolute() else HOME / f).resolve()
        rel = f.relative_to(HOME.resolve())
    except (ValueError, OSError):
        return False
    if f.exists() or not rel.parts or rel.parts[0].lower() == "appdata":
        return False
    if any(part.startswith(".") for part in rel.parts):
        return False
    return f.suffix.lower() not in NO_AUTO_WRITE_EXT and f.name.lower() not in ("desktop.ini", "autorun.inf")
