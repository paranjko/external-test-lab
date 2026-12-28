import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location(
    'caddy', pathlib.Path(__file__).parent.parent / 'roles/edge/filter_plugins/caddy.py')
caddy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(caddy)

UP = '127.0.0.1:8000'

DONE = '''{$PUBLIC_HOST} {
  @chain path /chain-rpc/* /chain-api/*
  handle @chain {
    reverse_proxy 127.0.0.1:8000 {
      transport http {
        proxy_protocol v2
        keepalive off
      }
      header_up Host {$PUBLIC_HOST}
    }
  }
  handle {
    reverse_proxy https://{$PUBLIC_EDGE_HOST} {
      transport http {
        tls_server_name {$PUBLIC_EDGE_HOST}
      }
    }
  }
}
'''

TABS = '''node0.example.org {
\t# BEGIN gateway
\thandle_path /gateway/* {
\t\treverse_proxy 127.0.0.1:18146 {
\t\t\tflush_interval -1
\t\t}
\t}
\t# END gateway
\thandle {
\t\treverse_proxy 127.0.0.1:8000 {
\t\t\tflush_interval -1
\t\t}
\t}
}
'''

TABS_DONE = '''node0.example.org {
\t# BEGIN gateway
\thandle_path /gateway/* {
\t\treverse_proxy 127.0.0.1:18146 {
\t\t\tflush_interval -1
\t\t}
\t}
\t# END gateway
\thandle {
\t\treverse_proxy 127.0.0.1:8000 {
\t\t\ttransport http {
\t\t\t\tproxy_protocol v2
\t\t\t\tkeepalive off
\t\t\t}
\t\t\tflush_interval -1
\t\t}
\t}
}
'''


class ProxyProtocol(unittest.TestCase):
    def fix(self, text):
        return str(caddy.caddy_proxy_protocol(text, UP))

    def test_configured_file_is_unchanged(self):
        self.assertEqual(self.fix(DONE), DONE)

    def test_adds_transport_and_keeps_the_rest(self):
        self.assertEqual(self.fix(TABS), TABS_DONE)
        self.assertEqual(self.fix(TABS_DONE), TABS_DONE)

    def test_line_without_block(self):
        self.assertEqual(self.fix('handle {\n  reverse_proxy 127.0.0.1:8000\n}\n'),
                         'handle {\n  reverse_proxy 127.0.0.1:8000 {\n    transport http {\n'
                         '      proxy_protocol v2\n      keepalive off\n    }\n  }\n}\n')

    def test_fixes_an_existing_transport(self):
        text = DONE.replace('proxy_protocol v2', 'proxy_protocol v1').replace('        keepalive off\n', '')
        self.assertEqual(self.fix(text), DONE.replace(
            '        proxy_protocol v2\n        keepalive off\n',
            '        keepalive off\n        proxy_protocol v2\n'))

    def test_other_transport_is_left_alone(self):
        text = 'reverse_proxy 127.0.0.1:8000 {\n  transport fastcgi {\n  }\n}\n'
        self.assertEqual(self.fix(text), text)

    def test_direct_port_removes_the_proxy_header_and_back(self):
        plain = str(caddy.caddy_proxy_protocol(DONE, UP, False))
        self.assertEqual(plain, DONE.replace('        proxy_protocol v2\n', ''))
        self.assertEqual(str(caddy.caddy_proxy_protocol(plain, UP, False)), plain)
        self.assertEqual(self.fix(plain), DONE)

    def test_other_upstreams_are_left_alone(self):
        text = 'reverse_proxy 127.0.0.1:80001 {\n  flush_interval -1\n}\n'
        self.assertEqual(self.fix(text), text)


class Json(unittest.TestCase):
    CONFIG = {'apps': {'http': {'servers': {'srv0': {'routes': [
        {'handle': [{'handler': 'reverse_proxy', 'upstreams': [{'dial': UP}],
                     'transport': {'protocol': 'http', 'proxy_protocol': 'v2', 'keep_alive': {'enabled': False}}}]},
        {'handle': [{'handler': 'reverse_proxy', 'upstreams': [{'dial': UP}]}]},
        {'handle': [{'handler': 'reverse_proxy', 'upstreams': [{'dial': '127.0.0.1:18146'}]}]},
        {'handle': [{'handler': 'file_server', 'hide': ['/edge/Caddyfile'], 'root': '/edge'}]},
    ]}}}}}

    def test_routes(self):
        self.assertEqual(caddy.caddy_proxy_routes(self.CONFIG, UP), [
            {'proxy_protocol': 'v2', 'keepalive_off': True},
            {'proxy_protocol': None, 'keepalive_off': False}])

    def test_drop_hide(self):
        out = caddy.caddy_drop_hide(self.CONFIG)
        self.assertNotIn('hide', out['apps']['http']['servers']['srv0']['routes'][3]['handle'][0])
        self.assertIn('hide', self.CONFIG['apps']['http']['servers']['srv0']['routes'][3]['handle'][0])


if __name__ == '__main__':
    unittest.main()
