import asyncio,sys,pytest,copy
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from resilient_market_data import Hub
from rsi_version_c_runner import MinuteStream as Common
from btc_rsi_d_runner import MinuteStream as BTCStream,Indicators as BTCIndicators
from eth_rsi_d_runner import MinuteStream as ETHStream,Indicators as ETHIndicators
from btc_rsi_d import VersionD
from eth_rsi_d import EthVersionD
from rsi_version_c import Bar
from async_paper_journal import AsyncPaperJournal

def test_fanout_load_slow_consumer_isolation():
    async def run():
        hub=Hub()
        sub=(("trades",frozenset(["BTCUSD"])),)
        slow=asyncio.Queue(2);healthy=[asyncio.Queue(64) for _ in range(13)]
        hub.clients.add((sub,slow))
        for q in healthy:hub.clients.add((sub,q))
        for batch in range(200):
            for i in range(50):hub.fanout(dict(type="trades",sy="BTCUSD",p=batch*50+i+1))
            for q in healthy:
                assert [q.get_nowait()["p"] for _ in range(50)]==list(range(batch*50+1,batch*50+51))
        assert hub.count["slow_consumer_disconnects"]==1
        assert slow.get_nowait() is None and len(hub.clients)==13
    asyncio.run(run())

def test_shared_d_runner_preserves_profiles_and_state():
    assert issubclass(BTCStream,Common) and issubclass(ETHStream,BTCStream)
    assert BTCIndicators is ETHIndicators
    for engine,cls,asset in [(VersionD(.5,paper=True),BTCStream,"BTC"),(EthVersionD(.05),ETHStream,"ETH")]:
        runner=cls(engine,None,None)
        fn,symbol,atr=runner.seed_spec()
        assert symbol==asset and atr is True
        hb=runner.heartbeat("warming")
        assert hb["asset"]==asset and hb["profile"].startswith(asset.lower()+"_") and hb["trading_enabled"] is False

def test_journal_failure_is_not_acknowledged(tmp_path):
    class Broken:
        saved=None
        def __init__(self,p):pass
        def save(self,e,hb):raise OSError("simulated disk failure")
        def close(self):pass
    e=SimpleNamespace(state={"position":{"stop":100}},events=[dict(kind="entry")])
    j=AsyncPaperJournal(tmp_path,factory=Broken)
    with pytest.raises(RuntimeError):j.save(e)
    assert e.events==[dict(kind="entry")] and j.saved is None
