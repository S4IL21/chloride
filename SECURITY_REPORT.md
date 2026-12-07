# 🔐 Chloride Security Analysis Report

**Generated:** December 7, 2026  
**Project:** Chloride v0.4.3 - Discord AI Agent Bot  
**Scope:** Comprehensive security audit covering authentication, injection, secrets, network, code execution, dependencies, and content safety

---

## Executive Summary

Chloride is a Discord AI bot with agent capabilities including code execution, background services, scheduled automations, and tool permissions. The security analysis reveals a **generally well-architected system** with multiple defense layers, but several **critical and high-severity issues** require immediate attention.

| Severity | Count | Key Areas |
|----------|-------|-----------|
| 🔴 **Critical** | 5 | Code execution, shell injection, Jinja2 SSTI, tier resolution |
| 🟠 **High** | 7 | Service ownership, environment exposure, automation persistence, dependencies |
| 🟡 **Medium** | 10 | Rate limiting, memory access, path traversal edge cases |
| 🟢 **Low** | 8 | Logging, documentation, minor improvements |

---

## 🔴 Critical Findings

### C1. Arbitrary Python Code Execution via `exec()`
| | |
|---|---|
| **File** | `chloride/utils.py:209` |
| **Severity** | 🔴 Critical |
| **CVSS** | 9.8 |

```python
exec(code, ns)
result = await asyncio.wait_for(ns['main'](*args), timeout=timeout)
```

**Issue:** The `run_code()` function executes arbitrary Python code with full access to `discord`, `client`, and `builtins`. Users with the `run_code` tool permission can:
- Access all Discord API methods
- Read/modify bot state and database
- Make arbitrary network requests
- Access filesystem via `os`, `pathlib`

**Recommendations:**
1. Run code in isolated subprocess with restricted imports
2. Use RestrictedPython or similar sandbox
3. Remove access to sensitive objects (engine, tokens)
4. Implement network/filesystem namespace isolation

---

### C2. Shell Command Injection via `shell=True`
| | |
|---|---|
| **File** | `chloride/agent.py:1020` |
| **Severity** | 🔴 Critical |
| **CVSS** | 9.8 |

```python
result = sp.run(command, shell=True, text=True, capture_output=True, timeout=timeout)
```

**Issue:** The `run_shell()` tool passes user-provided commands directly to shell, enabling:
- Command chaining (`;`, `&&`, `||`)
- Command substitution (`$(cmd)`, `` `cmd` ``)
- Environment variable injection
- Pipe and redirect manipulation

**Recommendations:**
1. Remove `shell=True` and use argument list form with `shlex.split()`
2. Implement command allowlisting
3. Run commands in isolated container/namespace
4. Add logging and alerting for sensitive command patterns

---

### C3. Jinja2 Server-Side Template Injection (SSTI)
| | |
|---|---|
| **File** | `chloride/prompts.py:90-98`, `chloride/agent.py:346` |
| **Severity** | 🔴 Critical |
| **CVSS** | 9.1 |

**Issue:** The memory file (`config.md.j2`) is included via Jinja2's `{% include %}`. Users with `write_memory` access can inject Jinja2 template syntax that executes on the next prompt generation.

**Example Attack:**
```jinja2
{{ config.__class__.__init__.__globals__['os'].system('whoami') }}
```

The current validation (`prompts.env.parse(content)`) only checks syntax, not security.

**Recommendations:**
1. Use `jinja2.sandbox.SandboxedEnvironment`
2. Strip Jinja2 delimiters (`{{`, `{%`, `{#`) from user memory content
3. Render memory content as literal text, not as template
4. Disable `{% include %}` for user-controlled files

---

### C4. Tier Resolution First-Match Bypass
| | |
|---|---|
| **File** | `chloride/config.py:114-126` |
| **Severity** | 🔴 Critical |
| **CVSS** | 8.5 |

```python
for name, tier in self.TIERS.items():
    if name == 'default':
        continue
    ids = tier.allowed_roles_or_user_ids
    if ids and candidate_ids.intersection(ids):
        return tier  # Returns first match, ignoring other matching tiers
```

**Issue:** `resolve_tier()` returns the **first** matching tier, not the most restrictive or specific. Users in multiple roles receive whichever tier is encountered first during dict iteration, which depends on config file ordering.

**Impact:** Users may receive unintended elevated permissions.

**Recommendations:**
1. Implement explicit tier priority ordering
2. Or merge permissions from all matching tiers with explicit precedence rules
3. Document the resolution behavior clearly

---

### C5. Scheduled Code Execution Persistence (Backdoor Risk)
| | |
|---|---|
| **File** | `chloride/reminders.py:68-85` |
| **Severity** | 🔴 Critical |
| **CVSS** | 8.8 |

```python
case 'code':
    res = await utils.run_code(
        code,
        'async def main(event, discord, client):', (event_args, discord, bot),
        timeout=60, quiet=True,
    )
```

**Issue:** Code automations persist in SQLite database and execute on schedule or events, providing:
- Persistent backdoor capability
- Time-delayed execution
- Event-triggered execution
- Code can be loaded from arbitrary file paths

**Mitigations Present:**
- Permission re-check at execution time
- Block check for banned users
- Requires both `set_automation` AND `run_code` permissions

**Recommendations:**
1. Add code review/approval workflow for scheduled code
2. Implement code signing for automations
3. Limit automation payload size
4. Sandbox automation execution environment

---

## 🟠 High Findings

### H1. Service Ownership Stored in Filesystem Manifests
| | |
|---|---|
| **File** | `chloride/services.py:259-274` |
| **Severity** | 🟠 High |

**Issue:** Service ownership is verified by re-parsing YAML manifests from disk. If the manifest is modified externally (e.g., via `run_code` or `write_file` tools), an attacker could hijack service ownership.

**Recommendation:** Store service ownership in database, not filesystem manifests.

---

### H2. Full Environment Passed to User Services
| | |
|---|---|
| **File** | `chloride/services.py:83` |
| **Severity** | 🟠 High |

```python
env = { **os.environ, **{ str(k): str(v) for k, v in self.env.items() } }
```

**Issue:** User-created services receive the **entire parent environment**, including `DISCORD_TOKEN` and all API keys. This is intentional but creates a significant trust boundary.

**Recommendations:**
1. Create separate tokens for user services
2. Filter sensitive environment variables
3. Document security implications clearly
4. Add warnings when creating services

---

### H3. Discord Token and API Keys in `os.environ`
| | |
|---|---|
| **Files** | `chloride/core.py:57-58`, `chloride/model.py:80-81` |
| **Severity** | 🟠 High |

**Issue:** Tokens are stored in `os.environ`, making them accessible to child processes and potentially to code executed via `run_code`/`run_shell` tools.

**Recommendation:** Use process-local credential stores; don't set tokens in environment after loading.

---

### H4. Automation Ownership Without Cryptographic Binding
| | |
|---|---|
| **File** | `chloride/reminders.py:133-142` |
| **Severity** | 🟠 High |

**Issue:** Automation ownership is tracked by `author_id` stored in job args. If APScheduler's SQLite backend is compromised, ownership could be bypassed.

**Recommendation:** Store automation ownership in a separate controlled table with integrity checks.

---

### H5. `config.yaml` Readable via File Tools
| | |
|---|---|
| **File** | `chloride/agent.py:16-17` |
| **Severity** | 🟠 High |

**Issue:** Users with file reading tools can potentially read `config.yaml` which contains secrets.

**Mitigations Present:**
- Access is tier-controlled
- System prompt instructs AI not to expose credentials

**Recommendation:** Move secrets to environment variables only, or implement file access deny rules for `config.yaml`.

---

### H6. Context Menu "Ask Me" May Allow Memory Tool Access
| | |
|---|---|
| **File** | `chloride/bot.py:127-139` |
| **Severity** | 🟠 High |

**Issue:** When a user triggers "Ask Me" on another user's message, `tool_allowlist` is set but `allow_memory_tools` may still be `True`.

**Recommendation:** Explicitly set `allow_memory_tools=False` for context menu requests on other users' messages.

---

### H7. Dependency Vulnerabilities (httpx, httpx2, h11)
| | |
|---|---|
| **Severity** | 🟠 High |

| Package | Version | CVEs |
|---------|---------|------|
| httpx | 0.28.1 | CVE-2026-142228 (memory exhaustion), CVE-2026-142229 (decoder chain), CVE-2025-43859 (h11 smuggling) |
| httpx2 | 2.17.1 | CVE-2026-142230 (memory exhaustion via iter_lines) |
| h11 | (verify) | CVE-2025-43859 (HTTP request smuggling) |

**Recommendations:**
1. Update httpx when patches are available (≥0.30.0)
2. Verify h11 version in lock file is ≥0.16.0
3. Add response size limits when using `iter_lines()`

---

## 🟡 Medium Findings

### M1. Rate Limit Bypass via Guild Context Switching
| **File** | `chloride/bot.py:810-828` |
|---|---|

**Issue:** Rate limits are keyed by `(guild_id, user_id)`. Users could exceed limits by using the bot across multiple servers or DMs.

**Recommendation:** Add global `(None, user_id)` rate tracking as secondary check.

---

### M2. No Automation Count Limits
| **File** | `chloride/agent.py:1407-1481` |
|---|---|

**Issue:** No limit on number of automations per user, enabling scheduler abuse.

**Recommendation:** Implement per-user automation quotas.

---

### M3. Missing Authorization Check in `list_services()`
| **File** | `chloride/agent.py:1661-1665` |
|---|---|

**Issue:** `list_services()` doesn't verify the caller has `create_service` permission at list time.

**Recommendation:** Add tier recheck in listing functions.

---

### M4. Insufficient Input Length Limits in Automations
| **File** | `chloride/agent.py:1407-1481` |
|---|---|

**Issue:** `set_automation` accepts `payload` without explicit size limits for code automations.

**Recommendation:** Add explicit size limits (e.g., 100KB).

---

### M5. Guild Settings Not Checking Block Status
| **File** | `chloride/setup.py:285-289` |
|---|---|

**Issue:** Setup wizard doesn't verify that guild admin hasn't been blocked.

**Recommendation:** Check block status in `SetupWizard.interaction_check()`.

---

### M6. Service Crash-Loop Recovery
| **File** | `chloride/services.py:210-212` |
|---|---|

**Issue:** Crash-loop only pauses until reboot.

**Recommendation:** Implement exponential backoff instead of hard pause.

---

### M7. Path Traversal Edge Cases in Service CWD
| **File** | `chloride/services.py:34-49` |
|---|---|

**Issue:** While `resolve()` handles symlinks, edge cases with bind mounts could bypass validation.

**Recommendation:** Use `os.path.realpath()` before `is_relative_to()`.

---

### M8. Model HTTP Client Missing Explicit Security Params
| **File** | `chloride/model.py:30-34` |
|---|---|

**Issue:** Unlike the web fetch client, doesn't explicitly set `trust_env=False` or `follow_redirects=False`.

**Recommendation:** Add explicit security parameters for defense in depth.

---

### M9. Memory File Size May Be Too Generous
| **File** | `chloride/agent.py:60` |
|---|---|

**Issue:** 128KB of memory content is included in every prompt, increasing API costs and prompt injection surface.

**Recommendation:** Consider reducing limit or implementing pagination.

---

### M10. Discord Search Results May Leak Channel Existence
| **File** | `chloride/agent.py:962-966` |
|---|---|

**Issue:** Visible count could leak information about hidden channel activity patterns.

**Recommendation:** Consider not returning `total_results` or use "some" vs "none".

---

## 🟢 Low Findings

| ID | Finding | Location | Recommendation |
|----|---------|----------|----------------|
| L1 | Placeholder tokens not validated on startup | `main.py:95,112` | Reject exact placeholder values |
| L2 | In-memory rate limits reset on restart | `bot.py:94,841` | Consider Redis-backed limits for HA |
| L3 | Error messages may contain stack traces | `agent.py:246-248` | Sanitize before returning to users |
| L4 | Sensitive commands logged in debug | `agent.py:1017` | Redact potential secrets |
| L5 | Tool groups mutable at module level | `config.py:8-25` | Freeze the dict |
| L6 | Moderation cleanup in read path | `moderation.py:25-27` | Use background cleanup |
| L7 | Reboot pending file not signed | `agent.py:1303-1307` | Sign/verify pending file |
| L8 | Empty tier when no TIERS configured | `config.py:115` | Log warning |

---

## ✅ Security Strengths

The codebase demonstrates many excellent security practices:

| Pattern | Location | Status |
|---------|----------|--------|
| Prompt Injection Defender | `agent.py:293-296` | ✅ Enabled |
| SQL Injection Prevention | `history.py` (SQLModel ORM) | ✅ Parameterized |
| Mass Mention Neutralization | `utils.py:149-184` | ✅ Implemented |
| AllowedMentions.none() | `bot.py:78` + 17 other locations | ✅ Comprehensive |
| Authorization Guardrails | `agent.py:181-187` | ✅ Every tool call |
| Dynamic Permission Refresh | `agent.py:148-154` | ✅ Per-tool recheck |
| Block Status Rechecking | Throughout codebase | ✅ All entry points |
| SSRF Protection (IP validation) | `agent.py:1098-1119` | ✅ ipaddress.is_global |
| DNS Rebinding Protection | `agent.py:1122-1132` | ✅ Custom backend |
| Path Traversal Prevention | `agent.py:1087-1095` | ✅ Allowlisted roots |
| Redirect Re-validation | `agent.py:1139-1165` | ✅ Per-hop check |
| Guild-Scoped Automations | `bot.py:909-944` | ✅ Cross-guild blocked |
| Isolated Analysis Agent | `agent.py:315-317` | ✅ No tools/memory |
| yaml.safe_load() Only | Throughout | ✅ No unsafe loaders |
| Fail-Closed Authorization | `config.py` | ✅ Default deny |
| Jinja Template Syntax Validation | `agent.py:342-346` | ✅ Parse before write |
| Memory File Locks | `agent.py:61,360,369,378,397` | ✅ Race prevention |
| Service Ownership Enforcement | `services.py:306-307` | ✅ Owner checks |
| Credential Separation for Images | `integrations.py:65-68` | ✅ No key leakage |

---

## 📋 Recommended Actions by Priority

### 🔴 Immediate (Critical)

| Priority | Action | Effort | Impact |
|----------|--------|--------|--------|
| 1 | **Sandbox Jinja2 environment** for memory inclusion | Medium | Prevents SSTI |
| 2 | **Replace `shell=True`** with explicit argument lists | Low | Prevents command injection |
| 3 | **Add code execution sandboxing** (subprocess isolation, seccomp) | High | Limits RCE impact |
| 4 | **Fix tier resolution** with explicit priority ordering | Medium | Prevents privilege escalation |
| 5 | **Update httpx** when patches available; verify h11 ≥0.16.0 | Low | Fixes CVEs |

### 🟠 Short-term (High)

| Priority | Action | Effort | Impact |
|----------|--------|--------|--------|
| 6 | Store service ownership in database | Medium | Prevents hijacking |
| 7 | Filter sensitive env vars from services | Low | Limits credential exposure |
| 8 | Add automation payload size limits | Low | Prevents abuse |
| 9 | Add global rate limiting | Medium | Prevents bypass |
| 10 | Set `allow_memory_tools=False` for context menus | Low | Prevents memory access |

### 🟡 Medium-term (Medium)

| Priority | Action | Effort | Impact |
|----------|--------|--------|--------|
| 11 | Implement automation count quotas | Medium | Prevents scheduler abuse |
| 12 | Add service crash exponential backoff | Low | Improves reliability |
| 13 | Add explicit security params to model HTTP client | Low | Defense in depth |
| 14 | Add block status check in setup wizard | Low | Consistency |
| 15 | Implement code signing for automations | High | Integrity verification |

---

## 🧪 Missing Test Coverage

The existing security tests are comprehensive but should add:

| Test | Priority | Purpose |
|------|----------|---------|
| `test_jinja2_ssti_blocked_in_memory` | 🔴 High | Verify template injection is blocked |
| `test_run_shell_rejects_dangerous_metacharacters` | 🔴 High | Test command injection prevention |
| `test_run_code_cannot_access_sensitive_env_vars` | 🔴 High | Verify sandbox effectiveness |
| `test_ssrf_rejects_private_ip_ranges` | 🟠 Medium | Test 10.x, 172.16.x, 192.168.x |
| `test_symlink_path_traversal_blocked` | 🟠 Medium | Verify symlink resolution |
| `test_automation_respects_max_per_user` | 🟡 Low | When quotas implemented |
| `test_blocked_user_automation_does_not_fire` | 🟡 Low | Additional coverage |

---

## 📊 Security Posture Summary

```
┌─────────────────────────────────────────────────────────────┐
│                    CHLORIDE SECURITY POSTURE                │
├─────────────────────────────────────────────────────────────┤
│  Authentication & Authorization    ████████░░  80%          │
│  Input Validation                  ██████░░░░  60%          │
│  Secrets Management                ███████░░░  70%          │
│  Network Security                  █████████░  90%          │
│  Code Execution Safety             ████░░░░░░  40%  ⚠️      │
│  Content Moderation                █████████░  90%          │
│  Dependency Security               ███████░░░  70%          │
│  Test Coverage                     ████████░░  80%          │
├─────────────────────────────────────────────────────────────┤
│  OVERALL SECURITY SCORE            ███████░░░  72%          │
└─────────────────────────────────────────────────────────────┘
```

**Key Strengths:**
- Excellent network security with SSRF/DNS rebinding protection
- Comprehensive content moderation and mention sanitization
- Multi-layer authorization with dynamic permission refresh
- Good test coverage for permission boundaries

**Key Weaknesses:**
- Code execution tools lack proper sandboxing
- Jinja2 template injection risk in memory system
- Shell command injection via `shell=True`
- Tier resolution ordering vulnerability

---

## Conclusion

Chloride demonstrates security-conscious design with multiple defense layers. However, the **code execution capabilities** (shell, Python, automations) represent significant risk and require immediate hardening. The recommended priority is:

1. **Sandbox code execution** - Highest impact mitigation
2. **Fix Jinja2 SSTI** - Critical vulnerability
3. **Remove shell=True** - Easy fix, high impact
4. **Fix tier resolution** - Prevents privilege escalation
5. **Update vulnerable dependencies** - Known CVEs

After addressing critical findings, focus on the high and medium issues to achieve a robust security posture suitable for production deployment.

---

*Report generated by comprehensive security analysis using 8 parallel security-focused investigations.*
