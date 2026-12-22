"""Dedicated read-only NinjaTrader MCP client. No broker execution tools."""
import asyncio, json, os, time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientMetadata, OAuthToken, OAuthClientInformationFull, OAuthMetadata

SERVER="https://mcp-demo.tradovateapi.com/mcp"
ALLOWED=frozenset({"search_contracts","market_history","market_snapshot"})
ROOT=Path(__file__).resolve().parent
PRIVATE=ROOT/"state/mes_direct/private"
REDIRECT="http://127.0.0.1:8765/callback"

class AuthRequired(RuntimeError): pass

def save_private(path,data):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    os.chmod(path.parent,0o700)
    tmp=path.with_suffix(".tmp")
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,"w") as f: json.dump(data,f)
    os.replace(tmp,path); os.chmod(path,0o600)

class Storage:
    def __init__(self,root=PRIVATE): self.root=Path(root)
    def read(self,name):
        p=self.root/name
        return json.loads(p.read_text()) if p.exists() else None
    async def get_tokens(self):
        d=self.read("tokens.json")
        return OAuthToken.model_validate(d["tokens"]) if d else None
    async def set_tokens(self,tokens):
        old=self.read("tokens.json") or {}
        d=tokens.model_dump(mode="json",exclude_none=True)
        if not d.get("refresh_token") and old:
            d["refresh_token"]=old["tokens"].get("refresh_token")
        save_private(self.root/"tokens.json",{"tokens":d,
            "expires_at":time.time()+tokens.expires_in-60 if tokens.expires_in else None})
    async def get_client_info(self):
        d=self.read("client.json")
        return OAuthClientInformationFull.model_validate(d) if d else None
    async def set_client_info(self,info):
        save_private(self.root/"client.json",info.model_dump(mode="json",exclude_none=True))

class Provider(OAuthClientProvider):
    async def _initialize(self):
        await super()._initialize()
        d=self.context.storage.read("tokens.json")
        if d: self.context.token_expiry_time=d.get("expires_at")
    async def _discover_refresh_metadata(self):
        if self.context.oauth_metadata is not None:
            return
        # Stored grants survive restarts; SDK endpoint discovery does not.
        # Public discovery never sends an access token or a refresh token.
        async with httpx.AsyncClient(timeout=15,follow_redirects=False) as discovery:
            response=await discovery.get("https://mcp-demo.tradovateapi.com/.well-known/oauth-protected-resource/mcp")
            response.raise_for_status()
            resource=response.json()
            if (resource.get("resource")!=SERVER or
                resource.get("authorization_servers")!=["https://demo.tradovateapi.com"]):
                raise ValueError("MES_AUTH_RESOURCE_OR_ISSUER_MISMATCH")
            response=await discovery.get("https://demo.tradovateapi.com/.well-known/oauth-authorization-server")
            response.raise_for_status()
            metadata=response.json()
        if (metadata.get("issuer")!="https://demo.tradovateapi.com" or
            metadata.get("token_endpoint")!="https://demo.tradovateapi.com/auth/oauthtoken"):
            raise ValueError("MES_AUTH_TOKEN_ENDPOINT_MISMATCH")
        self.context.auth_server_url="https://demo.tradovateapi.com"
        self.context.oauth_metadata=OAuthMetadata.model_validate(metadata)
    async def _refresh_token(self):
        await self._discover_refresh_metadata()
        req=await super()._refresh_token()
        data=dict(parse_qsl(req.content.decode()))
        data["resource"]=SERVER
        return httpx.Request("POST",str(req.url),headers={k:v for k,v in req.headers.items() if k.lower()!="content-length"},
                             content=urlencode(data).encode())

class Consent:
    def __init__(self): self.server=None; self.future=None
    async def start(self):
        loop=asyncio.get_running_loop(); self.future=loop.create_future()
        parent=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                parsed=urlsplit(self.path)
                args=dict(parse_qsl(parsed.query))
                if parsed.path!="/callback" or not args.get("state"):
                    self.send_error(400); return
                if args.get("error"):
                    loop.call_soon_threadsafe(parent.fail)
                elif args.get("code"):
                    loop.call_soon_threadsafe(parent.receive,args["code"],args["state"])
                else: self.send_error(400); return
                self.send_response(200); self.end_headers()
                self.wfile.write(b"Authorization received. You may close this tab.")
        self.server=ThreadingHTTPServer(("127.0.0.1",8765),Handler)
        import threading
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
    def receive(self,code,state):
        if not self.future.done(): self.future.set_result((code,state))
    def fail(self):
        if not self.future.done(): self.future.set_exception(AuthRequired("CONSENT_DENIED"))
    async def redirect(self,url):
        # This is the public authorization URL, never a token or callback code.
        save_private(PRIVATE/"authorization.json",{"url":url})
        print("AUTHORIZE_URL "+url,flush=True)
    async def callback(self): return await asyncio.wait_for(self.future,900)
    def close(self):
        if self.server: self.server.shutdown(); self.server.server_close()

async def no_redirect(url): raise AuthRequired("INTERACTIVE_AUTHORIZATION_REQUIRED")
async def no_callback(): raise AuthRequired("INTERACTIVE_AUTHORIZATION_REQUIRED")

def provider(consent=None):
    # Never emit SDK exception bodies that could contain an OAuth response.
    import logging
    logger=logging.getLogger("mcp.client.auth.oauth2")
    logger.handlers=[logging.NullHandler()]
    logger.propagate=False
    return Provider(server_url=SERVER,storage=Storage(),
        client_metadata=OAuthClientMetadata(
            client_name="Sandbox MES Read-Only Collector",
            redirect_uris=[REDIRECT],token_endpoint_auth_method="none",
            grant_types=["authorization_code","refresh_token"],
            scope="mcp:connect"),
        redirect_handler=consent.redirect if consent else no_redirect,
        callback_handler=consent.callback if consent else no_callback,
        timeout=900 if consent else 45)

@asynccontextmanager
async def connect(auth):
    async with httpx.AsyncClient(auth=auth,timeout=httpx.Timeout(60,read=90)) as http:
        async with streamable_http_client(SERVER,http_client=http) as streams:
            async with ClientSession(streams[0],streams[1]) as session:
                await session.initialize()
                yield session

async def call(session,name,args):
    if name not in ALLOWED: raise ValueError("READ_ONLY_TOOL_ALLOWLIST")
    result=await session.call_tool(name,args)
    if result.isError: raise RuntimeError("PROVIDER_TOOL_ERROR:"+name)
    data=result.structuredContent
    if data is None:
        parts=[c.text for c in result.content if c.type=="text"]
        if len(parts)!=1: raise ValueError("PROVIDER_JSON_REQUIRED")
        data=json.loads(parts[0])
    return data

async def authorize():
    marker=PRIVATE/"read_only_authorized.json"
    if marker.exists(): marker.unlink()
    consent=Consent(); await consent.start()
    try:
        async with connect(provider(consent)) as session:
            # No quotes requested at authorization; scopes are confirmed at consent.
            listing=await session.list_tools()
            names={t.name for t in listing.tools}
            if names & {"place_order","modify_order","cancel_order","close_position","update_risk_settings"}:
                raise AuthRequired("READ_ONLY_CONSENT_REQUIRED")
            if not ALLOWED.issubset(names): raise AuthRequired("MARKET_DATA_AND_CONTRACT_PERMISSIONS_REQUIRED")
            save_private(PRIVATE/"read_only_authorized.json",{"verified":True,"at":time.time()})
        print("AUTHORIZATION_SAVED",flush=True)
    finally:
        consent.close()
        p=PRIVATE/"authorization.json"
        if p.exists(): p.unlink()
