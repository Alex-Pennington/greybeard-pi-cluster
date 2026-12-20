"""Key-only management policy for newly imaged Pi workers."""
import base64
import ipaddress
import re

DROPIN = "/etc/ssh/sshd_config.d/00-greybeard.conf"
AUTH = "/etc/ssh/greybeard-root"
POLICY = """PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
AuthenticationMethods publickey
PermitRootLogin prohibit-password
Match User root
    AuthorizedKeysFile /etc/ssh/greybeard-root
    DisableForwarding yes
    PermitUserRC no
"""


def public(value):
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", value):
        raise ValueError("Expected a single Ed25519 public identity")
    buf = base64.b64decode(value.split()[1], validate=True)
    if not buf.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20") or len(buf) != 51:
        raise ValueError("Invalid public identity")
    return value


def files(settings, worker):
    net = ipaddress.IPv4Network(settings["lan"])
    if not net.is_private or net.prefixlen < 20 or net.is_loopback or net.is_link_local:
        raise ValueError("Expected an approved, directly connected management LAN")
    keys = [public(settings[k]) for k in ("operator", "maintenance")]
    if len(set(keys)) != 2 or any(" ".join(k.split()[:2]) in keys for k in worker):
        raise ValueError("Administrative identities must be distinct from ordinary logins")
    text = "".join(f'from="{net}",restrict{opt} {key}\n'
                   for opt, key in zip((",pty", ""), keys))
    return [dict(path=AUTH, owner="root:root", permissions="0600", content=text),
            dict(path=DROPIN, owner="root:root", permissions="0644", content=POLICY)]


def approved(user):
    """Accept the alternative cloud-init profile only with its full root policy."""
    try:
        entries = [r for r in user["write_files"] if r["path"].startswith(("/etc/ssh/", "/root/"))]
        auth, policy = entries
        a, b = auth["content"].splitlines()
        net = a.split('"')[1]
        cfg = dict(lan=net, operator=a.split(" ", 1)[1], maintenance=b.split(" ", 1)[1])
        return (user["disable_root"] is False and user["ssh_pwauth"] is False and
                entries == files(cfg, user["users"][0]["ssh_authorized_keys"]))
    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
        return False
