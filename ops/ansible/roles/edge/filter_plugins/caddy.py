"""Caddyfile and Caddy JSON helpers for the edge role."""
import copy
import re

try:
    from ansible.utils.unsafe_proxy import wrap_var
except ImportError:  # unit tests without Ansible
    def wrap_var(value):
        return value


def _code(line):
    return re.sub(r'(^|\s)#.*$', '', line).rstrip()


def _opens(line):
    return _code(line).endswith('{')


def _closes(line):
    return _code(line).strip() == '}'


def _block_end(lines, start):
    depth = 1
    for i in range(start + 1, len(lines)):
        if _opens(lines[i]):
            depth += 1
        elif _closes(lines[i]):
            depth -= 1
            if depth == 0:
                return i
    raise ValueError('unclosed block at line %d' % (start + 1))


def _indent(line):
    return line[:len(line) - len(line.lstrip())]


def _unit(indent):
    return '\t' if '\t' in indent else '  '


def _want(send):
    return {'proxy_protocol': 'proxy_protocol v2' if send else None, 'keepalive': 'keepalive off'}


def _transport_block(inner, unit, send):
    return [inner + 'transport http {'] + [inner + unit + v for v in _want(send).values() if v] + [inner + '}']


def _fix_transport(body, inner, unit, send):
    """Ensure keepalive off, and proxy_protocol v2 or none, inside a transport http block body."""
    want = _want(send)
    out, depth = [], 0
    for line in body:
        key = _code(line).split()[0] if _code(line).strip() else ''
        if depth == 0 and key in want:
            value = want.pop(key)
            if value:
                out.append(_indent(line) + value)
        else:
            out.append(line)
        if _opens(line):
            depth += 1
        elif _closes(line):
            depth -= 1
    return [inner + unit + v for v in want.values() if v] + out


def _fix_proxy(body, indent, send):
    """Body of a reverse_proxy block: add or fix its transport http block."""
    first = next((l for l in body if l.strip()), None)
    inner = _indent(first) if first is not None and len(_indent(first)) > len(indent) else indent + _unit(indent)
    unit = inner[len(indent):] if inner.startswith(indent) else _unit(inner)
    depth = 0
    for i, line in enumerate(body):
        m = re.match(r'^\s*transport\s+(\S+)\s*(\{)?$', _code(line))
        if depth == 0 and m:
            if m.group(1) != 'http':
                return body
            if not m.group(2):
                return body[:i] + _transport_block(_indent(line), unit, send) + body[i + 1:]
            end = _block_end(body, i)
            return body[:i + 1] + _fix_transport(body[i + 1:end], _indent(line), unit, send) + body[end:]
        if _opens(line):
            depth += 1
        elif _closes(line):
            depth -= 1
    return _transport_block(inner, unit, send) + body


def caddy_proxy_protocol(text, upstream, send=True):
    """Make every reverse_proxy to upstream use a new connection per request, with PROXY protocol v2 if send."""
    head = re.compile(r'^(\s*)reverse_proxy\s+' + re.escape(upstream) + r'\s*(\{)?$')
    lines = str(text).split('\n')
    out, i = [], 0
    while i < len(lines):
        m = head.match(_code(lines[i]))
        if not m:
            out.append(lines[i])
            i += 1
            continue
        indent = m.group(1)
        if not m.group(2):
            out.append('%sreverse_proxy %s {' % (indent, upstream))
            out += _transport_block(indent + _unit(indent), _unit(indent), send)
            out.append(indent + '}')
            i += 1
            continue
        end = _block_end(lines, i)
        out.append(lines[i])
        out += _fix_proxy(lines[i + 1:end], indent, send)
        out.append(lines[end])
        i = end + 1
    return wrap_var('\n'.join(out))


def _walk(node, found):
    if isinstance(node, dict):
        if node.get('handler') == 'reverse_proxy':
            found.append(node)
        for value in node.values():
            _walk(value, found)
    elif isinstance(node, list):
        for value in node:
            _walk(value, found)


def caddy_proxy_routes(config, upstream):
    """Routes of an adapted Caddy config that dial upstream, with their PROXY protocol state."""
    handlers = []
    _walk(config, handlers)
    routes = []
    for h in handlers:
        if upstream not in [u.get('dial') for u in h.get('upstreams', [])]:
            continue
        transport = h.get('transport') or {}
        routes.append({
            'proxy_protocol': transport.get('proxy_protocol'),
            'keepalive_off': (transport.get('keep_alive') or {}).get('enabled') is False,
        })
    return routes


def _drop(node, key):
    if isinstance(node, dict):
        node.pop(key, None)
        for value in node.values():
            _drop(value, key)
    elif isinstance(node, list):
        for value in node:
            _drop(value, key)
    return node


def caddy_drop_hide(config):
    """file_server hides the config file by its path; the path differs between load methods."""
    return _drop(copy.deepcopy(config), 'hide')


class FilterModule(object):
    def filters(self):
        return {
            'caddy_proxy_protocol': caddy_proxy_protocol,
            'caddy_proxy_routes': caddy_proxy_routes,
            'caddy_drop_hide': caddy_drop_hide,
        }
