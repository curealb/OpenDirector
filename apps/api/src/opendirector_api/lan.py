"""Opt-in, single-owner HTTPS entry point for an isolated private workspace."""
import argparse
import asyncio
from base64 import b64encode
from hmac import compare_digest
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

import uvicorn
from fastapi import Request, Response


class LanAccess:
    def __init__(self, address: str, port: int, password: bytes, *, ssh_browser_port: int | None = None):
        ip = IPv4Address(address)
        if not any(ip in IPv4Network(net) for net in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
            raise ValueError(address)
        if not 1024 <= port <= 65535:
            raise ValueError(port)
        if ssh_browser_port is not None and not 1024 <= ssh_browser_port <= 65535:
            raise ValueError(ssh_browser_port)
        self.ssh_browser_port = ssh_browser_port
        self.authority = f'{ip}:{port}'
        if len(password) < 32 or not password.isascii() or not password.isalnum():
            raise ValueError('OpenDirector')
        self.expected_authorization = b'Basic ' + b64encode(b'od:' + password)

    def reject(self, request: Request) -> Response | None:
        headers = request.headers
        scheme, authority = 'https', self.authority
        if self.ssh_browser_port is not None and request.scope['scheme'] == 'http':
            server = request.scope.get('server')
            if not server or server[0] != '127.0.0.1' or not request.client or request.client.host != '127.0.0.1':
                return Response(status_code=403)
            scheme, authority = 'http', f'127.0.0.1:{self.ssh_browser_port}'
        if request.scope['scheme'] != scheme or headers.getlist('host') != [authority]:
            return Response(status_code=403)
        if headers.getlist('origin') not in ([], [f'{scheme}://{authority}']):
            return Response(status_code=403)
        if headers.get('sec-fetch-site') in ('cross-site', 'same-site'):
            return Response(status_code=403)
        credentials = headers.getlist('authorization')
        if len(credentials) != 1 or not compare_digest(
            credentials[0].encode('latin1'), self.expected_authorization
        ):
            return Response(status_code=401, headers={'WWW-Authenticate': 'Basic realm="OpenDirector"'})
        return None


class SshRemoteServer(uvicorn.Server):
    """Run both listeners with one workspace lifespan and one shutdown sequence."""

    async def startup(self, sockets=None):
        await super().startup(sockets)
        if not self.started:
            return

        def protocol():
            return self.config.http_protocol_class(
                config=self.config, server_state=self.server_state, app_state=self.lifespan.state,
            )

        try:
            loopback = await asyncio.get_running_loop().create_server(
                protocol, host='127.0.0.1', port=self.config.port, backlog=self.config.backlog,
            )
        except OSError:
            await self.shutdown(sockets)
            raise
        self.servers.append(loopback)


def main():
    from .main import create_app

    parser = argparse.ArgumentParser()
    parser.add_argument('--address', required=True)
    parser.add_argument('--port', type=int, default=18000)
    parser.add_argument('--ssh-browser-port', type=int)
    parser.add_argument('--cert', required=True)
    parser.add_argument('--key', required=True)
    parser.add_argument('--password-file', type=Path, required=True)
    args = parser.parse_args()
    password = args.password_file.read_bytes().strip()
    access = LanAccess(args.address, args.port, password, ssh_browser_port=args.ssh_browser_port)
    del password
    config = uvicorn.Config(
        create_app(lan_access=access), host=args.address, port=args.port,
        ssl_certfile=args.cert, ssl_keyfile=args.key, proxy_headers=False,
        access_log=False, ws='none', timeout_graceful_shutdown=15,
    )
    server = SshRemoteServer if args.ssh_browser_port is not None else uvicorn.Server
    server(config).run()


if __name__ == '__main__':
    main()
