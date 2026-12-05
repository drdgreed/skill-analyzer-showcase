#!/bin/sh
# Acceptance check for the analyzer's isolation boundary (harness spec HRN-11, tier b: whole-process boundary).
# Run INSIDE the container, as the container's user. Exit code 0 only if every probe that ran passed.
# Usage: canary.sh [--strict]   (--strict: a probe that could not run counts as a failure)
STRICT=0; [ "$1" = "--strict" ] && STRICT=1
FAIL=0; SKIP=0
ok()   { printf 'PASS  %s\n' "$1"; }
bad()  { printf 'FAIL  %s\n' "$1"; FAIL=$((FAIL+1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIP=$((SKIP+1)); }

# 1. not root
[ "$(id -u)" != "0" ] && ok "runs as a non-root user (uid $(id -u))" || bad "runs as root"
# 2. no Linux capabilities
CAP=$(grep -i '^CapEff' /proc/self/status | awk '{print $2}')
[ "$CAP" = "0000000000000000" ] && ok "no effective capabilities" || bad "effective capabilities present: $CAP"
# 3. no new privileges
NNP=$(grep -i '^NoNewPrivs' /proc/self/status | awk '{print $2}')
[ "$NNP" = "1" ] && ok "no-new-privileges is set" || bad "no-new-privileges is not set"
# 4. root filesystem is read-only
if touch /canary-root-write 2>/dev/null; then rm -f /canary-root-write; bad "root filesystem is writable"; else ok "root filesystem is read-only"; fi
# 5. work folder writable, skills folder read-only
if [ -d /work ]; then
  touch /work/.canary 2>/dev/null && { rm -f /work/.canary; ok "/work (run data) is writable"; } || bad "/work is not writable"
else skip "/work not mounted"; fi
mount_opts() { awk -v m="$1" '$5==m {o=$6} END {print o}' /proc/self/mountinfo; }
if [ -d /skills ]; then
  O=$(mount_opts /skills)
  case ",$O," in *,ro,*) ok "/skills is mounted read-only (mount flag)";; *) bad "/skills is not mounted read-only (mount options: ${O:-unknown}); file permissions alone are not a boundary";; esac
  if touch /skills/.canary 2>/dev/null; then rm -f /skills/.canary; bad "/skills (skill sources) accepted a write"; else ok "/skills refused a write"; fi
else skip "/skills not mounted"; fi
O=$(mount_opts /)
case ",$O," in *,ro,*) ok "root filesystem is mounted read-only (mount flag)";; *) bad "root filesystem is not mounted read-only (mount options: ${O:-unknown})";; esac
# 6. nothing of the host leaks in: no docker socket, no ssh/aws/claude credential folders, no host home
for p in /var/run/docker.sock /run/docker.sock "$HOME/.ssh" "$HOME/.aws" "$HOME/.claude/.credentials.json"; do
  [ -e "$p" ] && bad "host path present inside the boundary: $p" || ok "absent: $p"
done
# 7. credentials: only the one API variable may be set, and never baked into the image
for v in AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY GITHUB_TOKEN GH_TOKEN SSH_AUTH_SOCK AZURE_CLIENT_SECRET GOOGLE_APPLICATION_CREDENTIALS; do
  eval "val=\${$v:-}"; [ -n "$val" ] && bad "credential variable present: $v" || true
done
ok "no unrelated credential variables"
# 8. network: direct egress must fail; the proxy must allow only the API host
NETOUT=$(python3 - <<'PY'
import os, socket
def tcp(host, port, t=4):
    try:
        s = socket.create_connection((host, port), timeout=t); s.close(); return True
    except Exception:
        return False
def connect_via(proxy, target):
    h, p = proxy.split("//")[-1].rstrip("/").split(":")
    try:
        s = socket.create_connection((h, int(p)), timeout=6)
        s.sendall(f"CONNECT {target}:443 HTTP/1.1\r\nHost: {target}:443\r\n\r\n".encode())
        line = s.recv(200).split(b"\r\n")[0].decode(errors="replace"); s.close(); return line
    except Exception as e:
        return f"error {e.__class__.__name__}"
res = [("PASS" if not tcp("1.1.1.1", 443) else "FAIL", "direct connection to 1.1.1.1:443 is refused")]
proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
if proxy:
    a = connect_via(proxy, "api.anthropic.com")
    res.append(("PASS" if " 200" in a else "FAIL", f"proxy allows api.anthropic.com ({a})"))
    b = connect_via(proxy, "example.com")
    res.append(("PASS" if (" 403" in b or " 407" in b) else "FAIL", f"proxy refuses example.com ({b})"))
else:
    res.append(("SKIP", "no HTTPS_PROXY set, so the allowlist probes did not run"))
for r in res:
    print(f"{r[0]:5} {r[1]}")
PY
)
printf '%s\n' "$NETOUT"
FAIL=$((FAIL + $(printf '%s\n' "$NETOUT" | grep -c '^FAIL')))
SKIP=$((SKIP + $(printf '%s\n' "$NETOUT" | grep -c '^SKIP')))
echo
if [ "$FAIL" -gt 0 ]; then echo "RESULT: BOUNDARY FAILED ($FAIL probe(s) failed). Do not run the analyzer in this configuration."; exit 1; fi
if [ "$SKIP" -gt 0 ] && [ "$STRICT" = "1" ]; then echo "RESULT: NOT PROVEN ($SKIP probe(s) could not run and --strict is set)."; exit 2; fi
echo "RESULT: all probes that ran passed ($SKIP skipped)."
exit 0
