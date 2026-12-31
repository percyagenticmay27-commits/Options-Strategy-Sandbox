"""Sandbox-owned read-only acquisition; shared parsing helpers are import-only."""
import copy
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from option_bot.ops_collector import Collector, rows, native_bars, fresh_quote
from option_bot.local_paper import FLAGS, _fresh

class SandboxCollector(Collector):
    def __init__(self,*args,required_ids=None,**kwargs):
        super().__init__(*args,**kwargs)
        self.required_ids=required_ids or (lambda:set())
    async def history(self):
        now=self.clock()
        start=(now-timedelta(days=21)).replace(hour=0,minute=0,second=0,microsecond=0)
        if self.bar_cache.get("SPY"):
            start=self.clock()-timedelta(days=1)
        response=await self.get("get_equity_historicals",symbols=["SPY"],interval="5minute",
            bounds="regular",adjustment_type="split",start_time=start.isoformat(),end_time=now.isoformat())
        items={r["symbol"]:r for r in rows(response,"results")}
        incoming=native_bars(items["SPY"],self.clock())
        merged={b["timestamp"]:b for b in self.bar_cache.get("SPY",[])+incoming}
        self.bar_cache["SPY"]=sorted(merged.values(),key=lambda b:b["timestamp"])[-2500:]
        return copy.deepcopy(self.bar_cache)
    async def entry(self):
        self.raw=[];now=self.clock();day=now.astimezone(__import__("zoneinfo").ZoneInfo("America/New_York")).date().isoformat()
        errors=[];bars={}
        try:bars=await self.history()
        except Exception:
            bars=copy.deepcopy(self.bar_cache)
            errors.append({"symbol":"SPY","reason_code":"SIGNAL_HISTORY_REFRESH_FAILED"})
        volatility=await self.volatility_context()
        contracts={}
        for symbol in ("SPX","XSP"):
            try:contracts[symbol]=await self.discover(symbol,day)
            except Exception:
                contracts[symbol]=[]
                errors.append({"symbol":symbol,"reason_code":"VERIFIED_CONTRACT_DISCOVERY_FAILED"})
        if self.indexes is None:
            self.indexes=rows(await self.get("get_indexes",symbols="SPX,XSP"),"indexes")
        if {r["symbol"] for r in self.indexes}!={"SPX","XSP"}:
            raise ValueError("EXACT_INDEX_IDENTITIES_REQUIRED")
        iq=rows(await self.get("get_index_quotes",instrument_ids=[r["id"] for r in self.indexes]),"quotes")
        spots={q["symbol"]:Decimal(str(q["value"])) for q in iq}
        needed=set(self.required_ids())
        selected={}
        for symbol,available in contracts.items():
            keep={}
            if symbol in spots:
                for right in ("call","put"):
                    candidates=sorted((r for r in available if r["type"]==right),
                        key=lambda r:abs(Decimal(str(r["strike_price"]))-spots[symbol]))
                    keep.update({r["instrument_id"]:r for r in candidates[:80]})
            keep.update({r["instrument_id"]:r for r in available if r["instrument_id"] in needed})
            selected[symbol]=list(keep.values())
        ids=[r["instrument_id"] for v in selected.values() for r in v]
        quotes=await self.quotes(ids) if ids else {}
        # References are fetched after the full option quote surface.
        eq=rows(await self.get("get_equity_quotes",symbols=["SPY"]),"results")
        iq=rows(await self.get("get_index_quotes",instrument_ids=[r["id"] for r in self.indexes]),"quotes")
        refs={}
        for item in eq:
            q=item.get("quote") or {}
            if q.get("state")=="active" and q.get("has_traded") is True:
                refs[q["symbol"]]={"symbol":q["symbol"],"price":q["last_trade_price"],
                    "timestamp":q["venue_last_trade_time"]}
        for q in iq:
            identity=next((r for r in self.indexes if r["id"]==q["instrument_id"]),None)
            if not identity or identity["symbol"]!=q["symbol"] or q.get("state") not in ("","active"):
                raise ValueError("INDEX_QUOTE_IDENTITY_MISMATCH")
            refs[q["symbol"]]={"symbol":q["symbol"],"instrument_id":q["instrument_id"],
                "price":q["value"],"timestamp":q["venue_timestamp"]}
        now=self.clock()
        document={**FLAGS,"source":"ROBINHOOD_MCP_RESEARCH","research_only":True,
            "source_schema_version":"OPTION_RESEARCH_V2","generated_at_utc":now.isoformat(),
            "symbols":{},"regime_references":volatility,"market_context":{"benchmark_bars":bars,"reference_quotes":refs},
            "collection_events":errors}
        for symbol,items in selected.items():
            good=[{**r,"quote":quotes[r["instrument_id"]]} for r in items
                if r["instrument_id"] in quotes and fresh_quote(quotes[r["instrument_id"]],now)]
            document["symbols"][symbol]={"bar_source_symbol":"SPY","bars":bars.get("SPY",[]),"contracts":good}
            if not good:errors.append({"symbol":symbol,"reason_code":"STALE_OR_MISSING_OPTION_QUOTES"})
        if not any(v["contracts"] for v in document["symbols"].values()):
            raise ValueError("NO_FRESH_OPTION_QUOTES")
        archive,digest=self.archive("sandbox_options")
        document["acquisition"]={"raw_archive":archive,"sha256":digest}
        return document,{}
