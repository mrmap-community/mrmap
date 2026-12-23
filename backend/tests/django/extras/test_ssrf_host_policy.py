"""The configurable host allow and deny list of every server-side fetch (#1474, SEC-16).

The address behind a URL is judged at the moment the connection is created, so a name cannot
answer as one address for the check and another for the socket, and every redirect hop is
judged as its own target. A loopback listener is the fetchable endpoint of these tests: a
refused address must never be connected to at all, so the loopback case carries both the
assertion that the policy opens when it is told to and the assertion that it stays closed.
"""
import base64
import ipaddress
import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.test import SimpleTestCase, override_settings
from extras import ssrf
from extras.ssrf import (GuardedHTTPAdapter, GuardedSession, address_is_allowed,
                         host_is_allowed, judge_targets, url_is_fetchable)
from registry.models.metadata import fetch_metadata_document
from registry.models.service import WebMapService
from registry.ows_lib.wms.wms import WebMapServiceClient
from requests import Request, Session
from requests.exceptions import ConnectionError

#: a public address, as the address of a service which is meant to be registered
PUBLIC = '93.184.216.34'


def _literal_of(host):
    """The address a host string spells out, None for a name"""
    try:
        return ipaddress.ip_address((host or '').strip().strip('[]'))
    except ValueError:
        return None


#: the closed default: production, with neither list configured
CLOSED = override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='',
                           MRMAP_FETCH_DENY_NETWORKS='')


@CLOSED
class AddressPolicyTest(SimpleTestCase):
    """the verdict of one address, with the default ranges and with configured entries"""

    def test_public_addresses_are_allowed_by_the_default(self):
        for address in (PUBLIC, '2001:4860:4860::8888'):
            with self.subTest(address=address):
                self.assertTrue(address_is_allowed(ipaddress.ip_address(address)))

    def test_special_use_addresses_are_refused_by_the_default(self):
        refused = ['127.0.0.1', '127.5.5.5', '10.1.2.3', '172.16.5.4', '192.168.1.1',
                   '169.254.169.254', '100.64.0.1', '198.18.0.1', '0.0.0.0', '224.0.0.5',
                   '240.0.0.1', '::1', 'fe80::1', 'fc00::1', 'ff02::1', '2001:db8::1']
        for address in refused:
            with self.subTest(address=address):
                self.assertFalse(address_is_allowed(ipaddress.ip_address(address)), address)

    def test_an_address_embedded_in_ipv6_is_refused_as_the_address_it_carries(self):
        embedded = ['::ffff:127.0.0.1', '::7f00:1', '2002:7f00:1::', '64:ff9b::7f00:1',
                    '::ffff:169.254.169.254', '2002:c0a8:5::']
        for address in embedded:
            with self.subTest(address=address):
                self.assertFalse(address_is_allowed(ipaddress.ip_address(address)), address)

    def test_the_documentation_block_inside_the_teredo_prefix_is_refused(self):
        self.assertFalse(address_is_allowed(ipaddress.ip_address('2001:db8:1234::')))

    def test_an_allow_entry_grants_a_refused_range(self):
        with override_settings(MRMAP_FETCH_ALLOW_NETWORKS='10.20.0.0/16, 2001:0db8:1::/48'):
            self.assertTrue(address_is_allowed(ipaddress.ip_address('10.20.5.6')))
            self.assertTrue(address_is_allowed(ipaddress.ip_address('2001:db8:1::5')))
            self.assertFalse(address_is_allowed(ipaddress.ip_address('10.21.5.6')))

    def test_a_deny_entry_refuses_inside_a_granted_range(self):
        with override_settings(MRMAP_FETCH_ALLOW_NETWORKS='10.0.0.0/8',
                               MRMAP_FETCH_DENY_NETWORKS='10.20.30.40/32'):
            self.assertTrue(address_is_allowed(ipaddress.ip_address('10.1.1.1')))
            self.assertFalse(address_is_allowed(ipaddress.ip_address('10.20.30.40')))

    def test_a_deny_entry_wins_over_the_public_default(self):
        with override_settings(MRMAP_FETCH_DENY_NETWORKS=f'{PUBLIC}/32'):
            self.assertFalse(address_is_allowed(ipaddress.ip_address(PUBLIC)))

    def test_an_allow_entry_wins_over_the_refused_default(self):
        with override_settings(MRMAP_FETCH_ALLOW_NETWORKS='169.254.0.0/16'):
            self.assertTrue(address_is_allowed(ipaddress.ip_address('169.254.1.1')))

    def test_both_lists_understand_the_embedded_spelling_of_an_address(self):
        with override_settings(MRMAP_FETCH_ALLOW_NETWORKS='10.0.0.0/8',
                               MRMAP_FETCH_DENY_NETWORKS='10.20.30.40/32'):
            self.assertFalse(address_is_allowed(ipaddress.ip_address('::ffff:10.20.30.40')))
            self.assertFalse(address_is_allowed(ipaddress.ip_address('64:ff9b::a14:1e28')))
            self.assertTrue(address_is_allowed(ipaddress.ip_address('::ffff:10.1.1.1')))

    def test_a_list_may_be_a_string_or_a_sequence(self):
        entries = ('10.20.0.0/16', '192.168.9.0/24')
        for spelling in (entries, list(entries), '10.20.0.0/16; 192.168.9.0/24'):
            with self.subTest(spelling=spelling):
                with override_settings(MRMAP_FETCH_ALLOW_NETWORKS=spelling):
                    self.assertTrue(address_is_allowed(ipaddress.ip_address('10.20.1.1')))
                    self.assertTrue(address_is_allowed(ipaddress.ip_address('192.168.9.9')))

    def test_an_unparseable_entry_is_ignored_with_a_warning(self):
        with self.assertLogs('extras.ssrf', level='WARNING') as logs:
            with override_settings(MRMAP_FETCH_ALLOW_NETWORKS='not-a-cidr, 10.0.0.0/8'):
                self.assertTrue(address_is_allowed(ipaddress.ip_address('10.9.9.9')))
        self.assertIn('not-a-cidr', '\n'.join(logs.output))

    def test_a_host_name_is_judged_by_its_addresses_and_not_by_its_text(self):
        self.assertTrue(host_is_allowed('internal.example'))
        self.assertTrue(url_is_fetchable('http://internal.example/x'))
        self.assertTrue(url_is_fetchable(f'http://{PUBLIC}/capabilities'))
        self.assertFalse(url_is_fetchable('http://169.254.169.254/latest/meta-data/'))
        self.assertFalse(url_is_fetchable('http://[::ffff:127.0.0.1]/x'))


class DevelopmentAllowanceTest(SimpleTestCase):
    """the ranges a deployment outside production may reach without naming them"""

    def test_the_own_ranges_are_granted_only_outside_production(self):
        for address in ('127.0.0.1', '10.0.0.1', '172.17.0.2', '192.168.1.5'):
            with override_settings(MRMAP_PRODUCTION=False, MRMAP_FETCH_DENY_NETWORKS='',
                                   MRMAP_FETCH_ALLOW_NETWORKS=''):
                self.assertTrue(address_is_allowed(ipaddress.ip_address(address)), address)
            with override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_DENY_NETWORKS='',
                                   MRMAP_FETCH_ALLOW_NETWORKS=''):
                self.assertFalse(address_is_allowed(ipaddress.ip_address(address)), address)

    def test_a_deny_entry_refuses_inside_the_development_allowance(self):
        with override_settings(MRMAP_PRODUCTION=False, MRMAP_FETCH_ALLOW_NETWORKS='',
                               MRMAP_FETCH_DENY_NETWORKS='127.0.0.1/32'):
            self.assertFalse(address_is_allowed(ipaddress.ip_address('127.0.0.1')))
            self.assertTrue(address_is_allowed(ipaddress.ip_address('127.0.0.2')))

    def test_an_allow_entry_grants_an_internal_range_in_production(self):
        with override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='10.30.0.0/16',
                               MRMAP_FETCH_DENY_NETWORKS=''):
            self.assertTrue(address_is_allowed(ipaddress.ip_address('10.30.1.1')))

    def test_a_publicly_spelled_address_is_granted_in_production(self):
        with override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='',
                               MRMAP_FETCH_DENY_NETWORKS=''):
            self.assertTrue(url_is_fetchable('https://services.example/wms'))


@CLOSED
class TargetCheckTest(SimpleTestCase):
    """`judge_targets`, the judgment one connection undergoes

    The lookup of a name is answered by a mock, so these tests judge the policy and not the
    resolver of the runner: an assertion here must not pass or fail depending on whether the
    environment has DNS, and it must not depend on what a name answers from the outside.
    """

    def test_an_unresolvable_host_is_refused_rather_than_allowed(self):
        # the error of a dead lookup is an unreachable target, never a judged one
        with patch('extras.ssrf.socket.getaddrinfo',
                   side_effect=socket.gaierror('Name or service not known')) as resolving:
            with self.assertRaisesRegex(ConnectionError, 'does not resolve'):
                judge_targets('does-not-exist.invalid', 80)
        resolving.assert_called_once()

    def test_a_name_which_resolves_to_nothing_is_refused_rather_than_allowed(self):
        # an empty answer is not an empty set of refused addresses: what cannot be judged
        # is not let through, or a name with a dropped record would reach the socket blind
        with patch('extras.ssrf.socket.getaddrinfo', return_value=[]) as resolving:
            with self.assertRaisesRegex(ConnectionError, 'does not resolve'):
                judge_targets('empty.example', 80)
        resolving.assert_called_once()

    def test_the_repeated_answers_of_a_name_are_judged_once_each_in_the_order_answered(self):
        # one endpoint multi-homed and load balanced: the caller is given every distinct
        # address exactly once, in the order of the very lookup the socket goes on - a second
        # question would be a second answer, which is the rebinding this module exists for
        answers = [(socket.AF_INET, 1, 6, '', (PUBLIC, 80)),
                   (socket.AF_INET6, 1, 6, '', ('2001:4860:4860::8888', 80)),
                   (socket.AF_INET, 1, 6, '', (PUBLIC, 80))]
        with patch('extras.ssrf.socket.getaddrinfo', return_value=answers) as resolving:
            self.assertEqual(judge_targets('multi.example', 80),
                             [PUBLIC, '2001:4860:4860::8888'])
        resolving.assert_called_once_with('multi.example', 80, 0, socket.SOCK_STREAM)

    def test_an_allowed_ip_literal_is_judged_without_asking_the_resolver(self):
        # an address which is spelled out is not a name to ask about: whoever resolved it
        # anyway could be answered something else than the address which was judged
        with patch('extras.ssrf.socket.getaddrinfo') as resolving:
            self.assertEqual(judge_targets(PUBLIC, 80), [PUBLIC])
        resolving.assert_not_called()

    def test_every_answer_of_a_name_is_judged(self):
        # one public, one internal: the rebinding setup the policy exists for
        answers = [(2, 1, 6, '', (PUBLIC, 80)), (2, 1, 6, '', ('10.1.1.1', 80))]
        with patch('extras.ssrf.socket.getaddrinfo', return_value=answers):
            with self.assertRaises(ConnectionError):
                judge_targets('rebind.example', 80)

    def test_a_name_which_only_answers_publicly_is_judged_through(self):
        # the addresses of the very lookup which was judged are what the caller connects to
        answers = [(2, 1, 6, '', (PUBLIC, 80))]
        with patch('extras.ssrf.socket.getaddrinfo', return_value=answers):
            self.assertEqual(judge_targets('services.example', 80), [PUBLIC])

    def test_a_tunneling_proxy_target_is_judged(self):
        answers = [(2, 1, 6, '', (PUBLIC, 3128))]
        with patch('extras.ssrf.socket.getaddrinfo', side_effect=lambda host, *a: answers
                   if host == 'proxy.example' else [(2, 1, 6, '', ('10.0.0.9', 80))]):
            with self.assertRaises(ConnectionError):
                judge_targets('proxy.example', 3128, tunnel=('internal.example', 80))


class ListeningServerTest(SimpleTestCase):
    """a loopback listener which counts the requests it actually answered"""

    def setUp(self):
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.requested.append(self.path)
                body = b'<Ok/>'
                self.send_response(200)
                self.send_header('Content-Type', 'application/xml')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.requested = []
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self._stop, server, thread)
        self.port = server.server_port
        self.origin = f'http://127.0.0.1:{self.port}'

    @staticmethod
    def _stop(server, thread):
        """stop the listener in the one order which cannot deadlock

        ``addCleanup`` runs its entries in reverse order, so joining in a separate entry would
        wait for a thread which the shutdown that frees it only reaches afterwards.
        """
        server.shutdown()
        thread.join(10)
        server.server_close()

    @staticmethod
    def _resolve(by_name):
        """a resolver answering ``by_name`` for names and the real one for literals

        Handing `return_value` to the resolver would answer a *literal* with the address list
        too, and `create_connection` would then walk that list itself: the test would pass no
        matter what the guard does, which is the trap a rebinding test has to avoid.
        """
        real_getaddrinfo = socket.getaddrinfo

        def resolving(host, port, *args):
            if _literal_of(host) is None and host in by_name:
                return by_name[host]
            return real_getaddrinfo(host, port, *args)

        return resolving


class GuardedSessionFetchingTest(ListeningServerTest):
    """a `GuardedSession` never opens a socket towards a refused address"""

    @CLOSED
    def test_a_refused_loopback_is_never_connected_to(self):
        with GuardedSession() as session, self.assertRaises(ConnectionError):
            session.get(f'{self.origin}/capabilities', timeout=5)
        self.assertEqual(self.requested, [])

    @override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='127.0.0.0/8',
                       MRMAP_FETCH_DENY_NETWORKS='')
    def test_an_allow_entry_lets_the_same_address_be_fetched(self):
        with GuardedSession() as session:
            response = session.get(f'{self.origin}/capabilities', timeout=5)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.requested, ['/capabilities'])

    @override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='127.0.0.0/8',
                       MRMAP_FETCH_DENY_NETWORKS='127.0.0.1/32')
    def test_a_deny_entry_refuses_an_address_inside_a_granted_range(self):
        with GuardedSession() as session, self.assertRaises(ConnectionError):
            session.get(f'{self.origin}/capabilities', timeout=5)
        self.assertEqual(self.requested, [])

    @override_settings(MRMAP_PRODUCTION=False, MRMAP_FETCH_ALLOW_NETWORKS='',
                       MRMAP_FETCH_DENY_NETWORKS='')
    def test_a_redirect_hop_is_judged_by_its_own_target(self):
        # the hop to a refused address is refused even when the first URL was granted
        with patch.object(ssrf, 'address_is_allowed',
                          side_effect=lambda address: str(address) != '127.0.0.1'):
            with self.assertRaises(ConnectionError):
                with GuardedSession() as session:
                    session.get(f'{self.origin}/capabilities', timeout=5)

    @override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='127.0.0.0/8',
                       MRMAP_FETCH_DENY_NETWORKS='')
    def test_a_plain_session_of_the_same_process_is_unaffected(self):
        with Session() as session:
            response = session.get(f'{self.origin}/capabilities', timeout=5)
        self.assertEqual(response.status_code, 200)

    @override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='127.0.0.0/8',
                       MRMAP_FETCH_DENY_NETWORKS='127.0.0.2/32')
    def test_a_name_which_answers_differently_to_the_guard_and_the_socket_is_never_connected_to(
            self):
        """the rebinding setup: judged and connected must be the answer of one lookup

        The name answers the granted loopback address to the first lookup and the refused
        decoy address to the next. Whoever resolved the name a second time for the socket
        would reach the decoy, which is what this asserts cannot happen: the decoy is never
        connected to, the judged address answers, and the name is asked exactly once.
        """
        asked = []
        real_getaddrinfo = socket.getaddrinfo

        def resolving(host, port, *args):
            if _literal_of(host) is not None:
                # a literal is resolved by the resolver it would really have
                return real_getaddrinfo(host, port, *args)
            asked.append(host)
            address = '127.0.0.1' if asked.count(host) == 1 else '127.0.0.2'
            return [(socket.AF_INET, 1, 6, '', (address, port))]

        decoy, decoy_hits = self._listener('127.0.0.2', self.port)
        with patch.object(ssrf.socket, 'getaddrinfo', side_effect=resolving):
            with GuardedSession() as session:
                response = session.get(
                    f'http://rebind.example:{self.port}/capabilities', timeout=5)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.requested, ['/capabilities'])
        self.assertEqual(decoy_hits, [],
                         'the refused decoy answered: the socket went where the guard never '
                         'looked')

    @override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='127.0.0.0/8',
                       MRMAP_FETCH_DENY_NETWORKS='')
    def test_a_name_whose_first_answer_times_out_falls_through_to_the_next(self):
        """the fallback `create_connection` gave per answer has to survive the single lookup

        Both answers are granted, so both may be dialed. The first black-holes the handshake
        and the second is the live listener: a guard which resolves the name itself has to
        keep walking the answer instead of giving up on the address which timed out, or a
        multi-homed service whose first record is dead fails probes it used to pass.
        """
        self._blackhole('127.0.0.2')
        answers = [(socket.AF_INET, 1, 6, '', ('127.0.0.2', self.port)),
                   (socket.AF_INET, 1, 6, '', ('127.0.0.1', self.port))]
        with patch.object(ssrf.socket, 'getaddrinfo',
                          side_effect=self._resolve({'multi.example': answers})):
            with GuardedSession() as session:
                response = session.get(
                    f'http://multi.example:{self.port}/capabilities', timeout=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.requested, ['/capabilities'])

    @override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='127.0.0.0/8',
                       MRMAP_FETCH_DENY_NETWORKS='')
    def test_a_name_whose_answers_all_fail_is_still_reported_as_unreachable(self):
        # falling through every answer must not turn a dead endpoint into a silent success
        self._blackhole('127.0.0.2')
        self._blackhole('127.0.0.3')
        answers = [(socket.AF_INET, 1, 6, '', ('127.0.0.2', self.port)),
                   (socket.AF_INET, 1, 6, '', ('127.0.0.3', self.port))]
        with patch.object(ssrf.socket, 'getaddrinfo',
                          side_effect=self._resolve({'dead.example': answers})):
            with GuardedSession() as session:
                with self.assertRaises(ConnectionError):
                    session.get(f'http://dead.example:{self.port}/capabilities', timeout=1)
        self.assertEqual(self.requested, [])

    def _blackhole(self, address):
        """a listening socket on ``address`` whose accept queue is full, so connects stall

        An address which is unreachable without refusing answers by dropping the handshake
        rather than by refusing it, and that is the difference a fallback has to tell apart:
        a refused address is a closed port, a dropped one is the timeout this simulates. The
        fill sockets get a timeout of their own so filling costs nothing when they stall.
        """
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((address, self.port))
        listener.listen(1)
        # fill the queue so the connect under test is the one which has to wait
        queued = [socket.socket() for _ in range(4)]
        for one in queued:
            one.settimeout(0.05)
            try:
                one.connect((address, self.port))
            except OSError:
                pass

        def release():
            for one in queued:
                one.close()
            listener.close()

        self.addCleanup(release)
        return listener

    def _listener(self, address, port=0):
        """another listener which counts what it answered, stopped with the test

        ``port`` lets a decoy sit on the very port of the fetched service, so a socket which
        re-resolved the name reaches an endpoint which really answers instead of a closed one.
        """
        hits = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Content-Length', '5')
                self.end_headers()
                self.wfile.write(b'SECRE')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer((address, port), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self._stop, server, thread)
        return server, hits


@override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='127.0.0.0/8',
                   MRMAP_FETCH_DENY_NETWORKS='')
class ProxyBypassTest(ListeningServerTest):
    """`NO_PROXY` of a fetch which goes through a configured proxy (#1953)

    A proxy is configured as a scheme map, `settings.PROXIES`, and requests applies a scheme
    map by looking it up for the scheme of the URL alone: an entry which is present is used,
    the bypass list is consulted only where requests builds the map from the environment
    itself. A session which is handed the map of the settings therefore sends a host the
    operator excluded to the proxy, and the guard has to undo that for every hop it opens.

    The proxy of these tests is a listener as well, and what it records is the request line
    it was given: a client which hands its request to a proxy spells the absolute URI into
    that line, a client which goes on its own spells the path. That is the observable
    difference between "asked the proxy" and "went directly", without a proxy protocol to
    imitate. The policy has to let the loopback listeners through, or the proxy question
    would never be the only thing left to judge.
    """

    def setUp(self):
        # the proxy of the runner's environment would answer where the settings say nothing,
        # and a bypass list inherited from it would decide the tests being run. The patch has
        # to outlive ``setUp`` and last for the whole test: it is the request itself which asks
        # the environment, not the session, and both spellings of every variable count.
        patcher = patch.dict(os.environ, {'no_proxy': '', 'NO_PROXY': '', 'http_proxy': '',
                                          'HTTP_PROXY': '', 'https_proxy': '', 'HTTPS_PROXY': '',
                                          'all_proxy': '', 'ALL_PROXY': ''})
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def _proxies(self, proxy, no_proxy):
        """the map of the settings, with the proxy of the test in its scheme entries"""
        return dict(settings.PROXIES, http=proxy, https=proxy, no_proxy=no_proxy)

    def _proxy(self, credentials=None, redirect_to=None):
        """a listener acting as the HTTP proxy, with the request lines and headers it saw

        ``credentials`` is the ``user:pass`` of the proxy URL; the credential may appear in
        one header only, ``Proxy-Authorization``, and only at the proxy. ``redirect_to`` makes
        it answer as a proxy which forwarded the request to a service that redirected: the
        client cannot tell the two apart, and neither can the guard.
        """
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, dict(self.headers)))
                self.send_response(302 if redirect_to else 200)
                if redirect_to:
                    self.send_header('Location', redirect_to)
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'OK')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self._stop, server, thread)
        authority = f'{credentials}@' if credentials else ''
        return f'http://{authority}127.0.0.1:{server.server_port}', seen

    def _answering(self, address):
        """a listener standing in for the fetched service, with path and headers per request"""
        return self._serving(address, 200)

    def _redirecting(self, address, location):
        """a listener which sends the fetch on to ``location`` instead of answering it"""
        return self._serving(address, 302, location=location)

    def _serving(self, address, status, location=None):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, dict(self.headers)))
                self.send_response(status)
                if location:
                    self.send_header('Location', location)
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'OK')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer((address, 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self._stop, server, thread)
        return server, seen

    @staticmethod
    def _asked_for(seen):
        """the request lines a listener was given, without the headers"""
        return [path for path, _ in seen]

    @staticmethod
    def _header_names(seen):
        return [[name.lower() for name in headers] for _, headers in seen]

    def test_an_excluded_address_is_reached_without_the_configured_proxy(self):
        """the shape of `build_ogc_service`: a prepared request sent through the session"""
        proxy, asked = self._proxy()
        origin, seen = self._answering('127.0.0.1')
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(proxy, '127.0.0.1')
        request = Request('GET', f'http://127.0.0.1:{origin.server_port}/capabilities')
        response = session.send(request.prepare(), timeout=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(seen), ['/capabilities'])
        self.assertEqual(asked, [], 'the excluded address was sent to the proxy')
        # the map is the configuration of the session; undoing it for one hop must not edit it
        self.assertEqual(session.proxies['http'], proxy)
        self.assertEqual(session.proxies['no_proxy'], '127.0.0.1')

    def test_an_address_which_is_not_excluded_is_still_sent_to_the_proxy(self):
        proxy, asked = self._proxy()
        origin, seen = self._answering('127.0.0.2')
        url = f'http://127.0.0.2:{origin.server_port}/capabilities'
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(proxy, '127.0.0.1')
        response = session.send(Request('GET', url).prepare(), timeout=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen, [], 'the service was reached past the proxy')
        # the absolute URI in the request line is what a client gives a proxy, never a path
        self.assertEqual(self._asked_for(asked), [url])

    def test_an_excluded_name_is_reached_without_the_configured_proxy(self):
        proxy, asked = self._proxy()
        origin, seen = self._answering('127.0.0.1')
        answers = [(socket.AF_INET, 1, 6, '', ('127.0.0.1', origin.server_port))]
        with patch.object(ssrf.socket, 'getaddrinfo',
                          side_effect=self._resolve({'proxytest.example': answers})):
            session = GuardedSession()
            self.addCleanup(session.close)
            session.proxies = self._proxies(proxy, 'proxytest.example')
            request = Request('GET', f'http://proxytest.example:{origin.server_port}'
                                     f'/capabilities')
            response = session.send(request.prepare(), timeout=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(seen), ['/capabilities'])
        self.assertEqual(asked, [], 'the excluded name was sent to the proxy')

    def test_the_credential_of_the_proxy_reaches_the_proxy_and_not_the_service(self):
        origin, seen = self._answering('127.0.0.1')
        proxy, asked = self._proxy(
            credentials='proxyuser:proxypass',
            redirect_to=f'http://127.0.0.1:{origin.server_port}/capabilities')
        service, direct = self._answering('127.0.0.2')
        url = f'http://127.0.0.2:{service.server_port}/capabilities'
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(proxy, '127.0.0.1')
        response = session.get(url, timeout=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(asked), [url])
        self.assertEqual(direct, [], 'the first hop went past the proxy')
        credential = 'Basic ' + base64.b64encode(b'proxyuser:proxypass').decode()
        self.assertEqual([headers.get('Proxy-Authorization') for _, headers in asked],
                         [credential], 'the proxy was not given its credential')
        self.assertEqual(self._asked_for(seen), ['/capabilities'])
        self.assertNotIn('proxy-authorization', self._header_names(seen)[0],
                         'the credential of the proxy travelled on to the service')

    def test_a_redirect_from_an_excluded_host_to_one_which_is_not_uses_the_proxy_again(self):
        """the proxy of the settings has to survive a hop which was sent directly

        requests threads the proxy map of the first hop into the next one, so a map stripped
        for the excluded host would leave the following host without the configured proxy too.
        """
        proxy, asked = self._proxy()
        origin, seen = self._answering('127.0.0.1')
        hop, redirected = self._redirecting('127.0.0.2', 'http://127.0.0.1:'
                                                         f'{origin.server_port}/other')
        url = f'http://127.0.0.2:{hop.server_port}/capabilities'
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(proxy, '127.0.0.2')
        response = session.get(url, timeout=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(redirected), ['/capabilities'])
        self.assertEqual(self._asked_for(asked), [f'http://127.0.0.1:{origin.server_port}/other'])
        self.assertEqual(seen, [], 'the second hop was reached past the proxy')

    def test_a_redirect_to_an_excluded_host_leaves_the_proxy_behind(self):
        origin, seen = self._answering('127.0.0.1')
        proxy, asked = self._proxy(
            redirect_to=f'http://127.0.0.1:{origin.server_port}/capabilities')
        service, direct = self._answering('127.0.0.2')
        url = f'http://127.0.0.2:{service.server_port}/capabilities'
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(proxy, '127.0.0.1')
        response = session.get(url, timeout=1)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(asked), [url], 'the first hop did not use the proxy')
        self.assertEqual(direct, [], 'the first hop went past the proxy')
        self.assertEqual(self._asked_for(seen), ['/capabilities'],
                         'the excluded host was sent to the proxy')

    @override_settings(MRMAP_PRODUCTION=True, MRMAP_FETCH_ALLOW_NETWORKS='',
                       MRMAP_FETCH_DENY_NETWORKS='')
    def test_an_excluded_address_is_still_refused_when_it_is_not_fetchable(self):
        """the bypass list is not a fetch allow list

        An operator who excludes a host from the proxy has said nothing about whether the
        server may fetch it, so the guard has to refuse it exactly as it refuses any other
        address outside the allow list - and must not hand it to the proxy on the way.
        """
        proxy, asked = self._proxy()
        origin, seen = self._answering('127.0.0.1')
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(proxy, '127.0.0.1')
        with self.assertRaises(ConnectionError):
            session.get(f'http://127.0.0.1:{origin.server_port}/capabilities', timeout=1)

        self.assertEqual(seen, [], 'the refused address answered the fetch')
        self.assertEqual(asked, [], 'the refused address was handed to the proxy')

    def test_the_proxy_of_the_request_is_used_and_not_the_proxy_of_the_session(self):
        """a proxy handed over for one request is the proxy of that request

        The map of the session travels along to the transport, so it must not decide where a
        hop goes which the request itself gave a proxy to.
        """
        session_proxy, asked_session = self._proxy()
        request_proxy, asked_request = self._proxy()
        service, seen = self._answering('127.0.0.2')
        url = f'http://127.0.0.2:{service.server_port}/capabilities'
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(session_proxy, '')
        response = session.get(url, timeout=1, proxies=self._proxies(request_proxy, ''))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(asked_request), [url],
                         'the request did not go to the proxy of the request')
        self.assertEqual(asked_session, [], 'the request was sent to the proxy of the session')
        self.assertEqual(seen, [], 'the service was reached past the proxy')

    def test_the_proxy_of_the_request_survives_a_redirect_out_of_the_exclusion(self):
        """the proxy of the request is the proxy of every hop of a redirect chain

        ``requests`` resolves the chain with the one map of the first hop, so a map which was
        emptied for the excluded hop leaves the following host without a proxy too - and the
        session, which still holds its own map, answers where the request said otherwise.
        """
        session_proxy, asked_session = self._proxy()
        request_proxy, asked_request = self._proxy()
        origin, seen = self._answering('127.0.0.1')
        hop, redirected = self._redirecting('127.0.0.2', 'http://127.0.0.1:'
                                                         f'{origin.server_port}/other')
        url = f'http://127.0.0.2:{hop.server_port}/capabilities'
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(session_proxy, '')
        request = Request('GET', url)
        response = session.send(request.prepare(), timeout=1,
                                proxies=self._proxies(request_proxy, '127.0.0.2'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(redirected), ['/capabilities'],
                         'the first hop was not reached directly')
        self.assertEqual(self._asked_for(asked_request),
                         [f'http://127.0.0.1:{origin.server_port}/other'],
                         'the proxy of the request was lost on the redirect')
        self.assertEqual(asked_session, [], 'a hop was sent to the proxy of the session')
        self.assertEqual(seen, [], 'the second hop was reached past the proxy')

    def test_the_proxy_of_the_request_survives_a_redirect_without_a_proxy_of_the_session(self):
        """the same for a session which configures no proxy of its own

        Without a proxy of the session there is nothing to trade the one of the request for,
        so a hop which lost it simply goes on its own and the service is reached past it.
        """
        request_proxy, asked_request = self._proxy()
        origin, seen = self._answering('127.0.0.1')
        hop, redirected = self._redirecting('127.0.0.2', 'http://127.0.0.1:'
                                                         f'{origin.server_port}/other')
        url = f'http://127.0.0.2:{hop.server_port}/capabilities'
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = {}
        response = session.get(url, timeout=1,
                               proxies=self._proxies(request_proxy, '127.0.0.2'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(redirected), ['/capabilities'],
                         'the first hop was not reached directly')
        self.assertEqual(self._asked_for(asked_request),
                         [f'http://127.0.0.1:{origin.server_port}/other'],
                         'the proxy of the request was lost on the redirect')
        self.assertEqual(seen, [], 'the second hop was reached past the proxy')

    def test_a_proxy_turned_off_for_the_request_wins_over_the_proxy_of_the_session(self):
        """a request which turns the proxy off is answered directly, on every hop"""
        session_proxy, asked_session = self._proxy()
        origin, seen = self._answering('127.0.0.1')
        hop, redirected = self._redirecting('127.0.0.2', 'http://127.0.0.1:'
                                                         f'{origin.server_port}/other')
        url = f'http://127.0.0.2:{hop.server_port}/capabilities'
        session = GuardedSession()
        self.addCleanup(session.close)
        session.proxies = self._proxies(session_proxy, '')
        response = session.get(url, timeout=1, proxies={'http': '', 'https': ''})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._asked_for(redirected), ['/capabilities'])
        self.assertEqual(self._asked_for(seen), ['/other'],
                         'a hop of a request without proxy was sent to the proxy of the session')
        self.assertEqual(asked_session, [], 'a turned off proxy was still asked')

    def test_the_no_proxy_of_the_environment_diverts_only_a_session_which_trusts_it(self):
        """the environment is asked for the bypass only where it is trusted anyway

        The map of these tests carries no bypass list of its own, so the environment is the
        only one left to answer the question - which is exactly what a session that does not
        trust it must not be asked about.
        """
        os.environ['NO_PROXY'] = '127.0.0.1'
        for trust_env in (True, False):
            with self.subTest(trust_env=trust_env):
                proxy, asked = self._proxy()
                origin, seen = self._answering('127.0.0.1')
                url = f'http://127.0.0.1:{origin.server_port}/capabilities'
                session = GuardedSession()
                self.addCleanup(session.close)
                session.trust_env = trust_env
                session.proxies = {'http': proxy, 'https': proxy}
                response = session.get(url, timeout=1)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._asked_for(seen),
                                 ['/capabilities'] if trust_env else [],
                                 'the service was not reached directly')
                self.assertEqual(self._asked_for(asked),
                                 [] if trust_env else [url],
                                 'the environment decided the proxy of a session '
                                 'which does not trust it')

    def test_a_proxy_of_any_key_is_not_asked_for_an_excluded_address(self):
        """the keys `requests.utils.select_proxy` answers a proxy from

        A proxy is configured per scheme, per scheme and host, or for every scheme, and the
        bypass has to cover the destination of each of them: one key which is missed leaves an
        excluded address behind the proxy, which is the bug of #1953. The map holds the proxy
        under this one key only, so that the lookup has to reach it.
        """
        for key in ('http://127.0.0.1', 'http', 'all://127.0.0.1', 'all'):
            with self.subTest(key=key):
                proxy, asked = self._proxy()
                origin, seen = self._answering('127.0.0.1')
                session = GuardedSession()
                self.addCleanup(session.close)
                session.proxies = {key: proxy, 'no_proxy': '127.0.0.1'}
                request = Request('GET', f'http://127.0.0.1:{origin.server_port}/capabilities')
                response = session.send(request.prepare(), timeout=1)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._asked_for(seen), ['/capabilities'])
                self.assertEqual(asked, [],
                                 f'the excluded address was sent to the "{key}" proxy')


@CLOSED
class FetchPathPolicyTest(SimpleTestCase):
    """the fetch paths of the registry ask through a session which carries the policy

    The `auth` of a service is a reverse relation, so reading it on an unsaved instance is a
    database query; `databases` grants it because these tests judge which session a service
    builds, and the lookup of its authentication is part of that path.
    """

    databases = {'default'}

    def test_the_session_of_a_service_is_guarded(self):
        service = WebMapService(id='00000000-0000-0000-0000-000000000000')
        session = service.get_session_for_request()
        self.assertIsInstance(session, GuardedSession)
        self.addCleanup(session.close)

    def test_a_missing_authentication_does_not_stop_the_guarded_session(self):
        service = WebMapService(id='00000000-0000-0000-0000-000000000000')
        with patch.object(type(service), 'auth',
                          new=property(lambda self: (_ for _ in ()).throw(ObjectDoesNotExist()))):
            session = service.get_session_for_request()
        self.assertIsInstance(session, GuardedSession)
        self.addCleanup(session.close)

    def test_the_adapter_of_a_service_session_carries_the_policy(self):
        service = WebMapService(id='00000000-0000-0000-0000-000000000000')
        session = service.get_session_for_request()
        self.addCleanup(session.close)
        for prefix in ('http://', 'https://'):
            with self.subTest(prefix=prefix):
                self.assertIsInstance(session.get_adapter(f'{prefix}example/x'),
                                      GuardedHTTPAdapter)

    def test_an_advertised_metadata_reference_is_fetched_through_the_guard(self):
        with patch('registry.models.metadata.GuardedSession') as guarded:
            with self.assertRaises(Exception):
                # the mocked answer is no document; what is asserted is who opened it
                fetch_metadata_document('http://10.0.0.9/md.xml')
        self.assertTrue(guarded.called)


class ClientSessionTest(SimpleTestCase):
    """the session an `OgcClient` asks through

    A client which only maps an already loaded capabilities document answers without ever
    asking anyone, which is what the serializer of a service list does for every WMS of the
    page. It must not pay for a session and its connection pool, and the client which does
    ask must get a session which carries the policy.
    """

    CAPABILITIES = (
        b'<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms"'
        b' xmlns:xlink="http://www.w3.org/1999/xlink">'
        b'<Service><Name>WMS</Name></Service>'
        b'<Capability><Request>'
        b'<GetCapabilities><Format>text/xml</Format><DCPType><HTTP><Get>'
        b'<OnlineResource xlink:href="https://example.test/wms?"/>'
        b'</Get></HTTP></DCPType></GetCapabilities>'
        b'<GetMap><Format>image/png</Format><DCPType><HTTP><Get>'
        b'<OnlineResource xlink:href="https://example.test/wms?"/>'
        b'</Get></HTTP></DCPType></GetMap></Request></Capability></WMS_Capabilities>')

    def test_a_client_which_never_asks_never_builds_a_session(self):
        # patched where it is looked up: core.py holds the name it imports itself
        with patch('registry.ows_lib.client.core.GuardedSession') as guarded:
            client = WebMapServiceClient(self.CAPABILITIES)
            # mapping the document and building a request out of it asks nobody anything -
            # this is the path of the service list serializer (#1774 review)
            self.assertEqual(client.service_type, 'WMS')
            self.assertIn('SERVICE=WMS', client.get_capabilities_request().url)
        guarded.assert_not_called()

    def test_the_session_of_a_client_is_guarded_and_its_own(self):
        first = WebMapServiceClient(self.CAPABILITIES)
        second = WebMapServiceClient(self.CAPABILITIES)
        self.addCleanup(first.session.close)
        self.addCleanup(second.session.close)
        self.assertIsInstance(first.session, GuardedSession)
        self.assertIsNot(first.session, second.session,
                         'two clients share one session and therefore one connection pool')
        for prefix in ('http://', 'https://'):
            with self.subTest(prefix=prefix):
                self.assertIsInstance(first.session.get_adapter(f'{prefix}example/x'),
                                      GuardedHTTPAdapter)

    def test_the_session_of_the_caller_is_the_session_of_the_client(self):
        given = Session()
        client = WebMapServiceClient(self.CAPABILITIES, session=given)
        self.assertIs(client.session, given)


class ConfiguredNetworksTest(SimpleTestCase):
    """`_networks`, the parser of what an operator writes"""

    def test_a_broken_entry_is_dropped_and_a_good_one_kept(self):
        with self.assertLogs('extras.ssrf', level='WARNING'):
            networks = ssrf._networks('10.0.0.0/8, garbage, 2001:db8::/32')
        self.assertEqual(networks, [ipaddress.ip_network('10.0.0.0/8'),
                                    ipaddress.ip_network('2001:db8::/32')])

    def test_a_host_without_a_prefix_is_read_as_one_address(self):
        self.assertEqual(ssrf._networks('10.1.2.3'), [ipaddress.ip_network('10.1.2.3/32')])

    def test_nothing_configured_is_an_empty_list(self):
        self.assertEqual(ssrf._networks(None), [])
        self.assertEqual(ssrf._networks('  , ; '), [])
