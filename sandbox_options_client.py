"""Sandbox-owned official Robinhood OAuth client; hard allowlist of market-data tools."""
from __future__ import annotations
import asyncio, json, os, time
from contextlib import asynccontextmanager
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs
ALLOWED=frozenset({"get_equity_historicals","get_equity_quotes","get_indexes","get_index_quotes","get_option_chains","get_option_instruments","get_option_quotes"})

SERVER="https://agent.robinhood.com/mcp/trading"
REDIRECT="http://127.0.0.1:8768/callback"

class AuthRequired(RuntimeError):
    pass

def private_write(path,value):
    from option_bot.local_paper import _atomic
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    os.chmod(path.parent,0o700)
    _atomic(path,value);os.chmod(path,0o600)

class Storage:
    def __init__(self,root):self.root=Path(root)
    def read(self,name):
        try:return json.loads((self.root/name).read_text())
        except FileNotFoundError:return None
    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken
        d=self.read("tokens.json")
        return OAuthToken.model_validate(d["tokens"]) if d else None
    async def set_tokens(self,tokens):
        d=tokens.model_dump(mode="json",exclude_none=True)
        previous=self.read("tokens.json") or {}
        if not d.get("refresh_token") and previous:
            d["refresh_token"]=previous["tokens"].get("refresh_token")
        private_write(self.root/"tokens.json",{"tokens":d,
            "expires_at":time.time()+tokens.expires_in-60 if tokens.expires_in else None})
    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull
        d=self.read("client.json")
        return OAuthClientInformationFull.model_validate(d) if d else None
    async def set_client_info(self,info):
        private_write(self.root/"client.json",info.model_dump(mode="json",exclude_none=True))

async def forbidden_redirect(url):
    raise AuthRequired("SEPARATE_SERVER_AUTH_REQUIRED")
async def forbidden_callback():
    raise AuthRequired("SEPARATE_SERVER_AUTH_REQUIRED")

def provider(private,consent=None):
    # SDK OAuth exception bodies can contain response content. Public status
    # records only our allowlisted codes and exception class.
    import logging
    oauth_logger=logging.getLogger("mcp.client.auth.oauth2")
    oauth_logger.handlers=[logging.NullHandler()]
    oauth_logger.propagate=False
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata
    import httpx
    from urllib.parse import parse_qsl,urlencode
    class Provider(OAuthClientProvider):
        async def _initialize(self):
            await super()._initialize()
            d=self.context.storage.read("tokens.json")
            if d:self.context.token_expiry_time=d.get("expires_at")
        async def _refresh_token(self):
            # A restarted SDK context has stored grants but no endpoint discovery.
            # Discover public metadata before asking the SDK to build refresh.
            if self.context.oauth_metadata is None:
                from mcp.shared.auth import OAuthMetadata
                async with httpx.AsyncClient(timeout=15) as discovery:
                    response=await discovery.get("https://agent.robinhood.com/.well-known/oauth-authorization-server")
                    response.raise_for_status()
                    metadata=response.json()
                if metadata.get("issuer")!=SERVER:
                    raise ValueError("AUTH_ISSUER_MISMATCH")
                endpoint=urlsplit(metadata.get("token_endpoint",""))
                if endpoint.scheme!="https" or endpoint.hostname!="api.robinhood.com":
                    raise ValueError("AUTH_TOKEN_ENDPOINT_NOT_ALLOWED")
                self.context.oauth_metadata=OAuthMetadata.model_validate(metadata)
            req=await super()._refresh_token()
            values=dict(parse_qsl(req.content.decode()));values["resource"]=SERVER
            return httpx.Request("POST",str(req.url),
                headers={k:v for k,v in req.headers.items() if k.lower()!="content-length"},
                content=urlencode(values).encode())
    return Provider(server_url=SERVER,storage=Storage(private),
        client_metadata=OAuthClientMetadata(client_name="Sandbox Options Market Data Only Collector",
            redirect_uris=[REDIRECT],token_endpoint_auth_method="none",
            grant_types=["authorization_code","refresh_token"],scope="internal"),
        redirect_handler=consent.redirect if consent else forbidden_redirect,
        callback_handler=consent.callback if consent else forbidden_callback,
        timeout=900 if consent else 40)

@asynccontextmanager
async def connect(private,consent=None):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with httpx.AsyncClient(auth=provider(private,consent),timeout=httpx.Timeout(45,read=60)) as http:
        async with streamable_http_client(SERVER,http_client=http) as streams:
            async with ClientSession(streams[0],streams[1]) as session:
                await session.initialize()
                yield session

class ReadOnlySession:
    def __init__(self,session,schemas):
        self.session=session;self.schemas=schemas
    @classmethod
    async def create(cls,session):
        listing=await session.list_tools()
        schemas={t.name:t.inputSchema for t in listing.tools}
        if not ALLOWED.issubset(schemas):raise ValueError("REQUIRED_MARKET_DATA_TOOLS_UNAVAILABLE")
        for name in ALLOWED:
            # ChatGPT connection IDs are not provider credentials or raw server arguments.
            if "link_id" in schemas[name].get("required",[]):
                raise ValueError("RAW_PROVIDER_REQUIRES_UNSUPPORTED_LINK_SELECTION")
        return cls(session,schemas)
    async def call(self,name,arguments):
        if name not in ALLOWED:raise ValueError("MARKET_DATA_ALLOWLIST")
        schema=self.schemas[name]
        if not set(schema.get("required",[])).issubset(arguments):
            raise ValueError("PROVIDER_ARGUMENTS_INCOMPLETE:"+name)
        result=await self.session.call_tool(name,arguments)
        if result.isError:
            # Error bodies can contain sensitive HTTP details. Only classify, never persist them.
            text=" ".join(getattr(c,"text","") for c in result.content).lower()
            if any(x in text for x in ("unauthorized","authentication required","reconnect","invalid_token","401")):
                raise AuthRequired("PROVIDER_AUTH_REQUIRED")
            raise ValueError("PROVIDER_TOOL_FAILED:"+name)
        d=result.structuredContent
        if d is None:
            parts=[c.text for c in result.content if getattr(c,"type","")=="text"]
            if len(parts)!=1:raise ValueError("PROVIDER_JSON_REQUIRED")
            d=json.loads(parts[0])
        if not isinstance(d,dict):raise ValueError("PROVIDER_OBJECT_REQUIRED")
        return d

class Consent:
    def __init__(self):self.server=None;self.future=None
    async def start(self):
        import threading
        loop=asyncio.get_running_loop();self.future=loop.create_future();parent=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                u=urlsplit(self.path);q=parse_qs(u.query)
                if u.path!="/callback" or not q.get("state"):
                    self.send_error(400);return
                if q.get("error"):loop.call_soon_threadsafe(parent.fail)
                elif q.get("code"):loop.call_soon_threadsafe(parent.receive,q["code"][0],q["state"][0])
                else:self.send_error(400);return
                self.send_response(200);self.end_headers()
                self.wfile.write(b"Authorization received. Return to ChatGPT.")
        self.server=ThreadingHTTPServer(("127.0.0.1",8768),Handler)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
    def receive(self,code,state):
        if not self.future.done():self.future.set_result((code,state))
    def fail(self):
        if not self.future.done():self.future.set_exception(AuthRequired("CONSENT_DENIED"))
    async def redirect(self,url):print("AUTHORIZE_URL "+url,flush=True)
    async def callback(self):return await asyncio.wait_for(self.future,900)
    def close(self):
        if self.server:self.server.shutdown();self.server.server_close()

async def authorize(private):
    private=Path(private);private.mkdir(parents=True,exist_ok=True,mode=0o700)
    consent=Consent();await consent.start()
    marker=private/"market_data_only_authorized.json"
    marker.unlink(missing_ok=True)
    try:
        async with connect(private,consent) as s:
            await ReadOnlySession.create(s)
            private_write(marker,{"verified":True,"at":time.time(),
                "provider_scope":"internal","client_tools":sorted(ALLOWED),
                "broker_submissions":0,"write_calls_locally_forbidden":True})
        print("AUTHORIZATION_SAVED_MARKET_DATA_CLIENT_ONLY",flush=True)
    finally:consent.close()

def is_auth_error(exc):
    if isinstance(exc,AuthRequired):return True
    if any(s in str(exc).lower() for s in ("invalid_grant","invalid_token","401","authorization_required")):return True
    return any(is_auth_error(c) for c in getattr(exc,"exceptions",()))
