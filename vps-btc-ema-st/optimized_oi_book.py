"""Sequence and CRC verification adapted from collector.py at 7c6d4eef9ea9d4c6ecebed42004ee9779c73933f."""
import zlib,math
class BadBook(Exception):pass
class DeltaBook:
    """Exchange sequence+CRC32 verified L2, no snapshot extrapolation."""
    def __init__(self,symbol='BTCUSD'):
        self.symbol=symbol;self.asks={};self.bids={};self.seq=None
    @staticmethod
    def apply(book, changes):
        if not isinstance(changes,list):raise BadBook('invalid level array')
        for row in changes:
            if not isinstance(row,list) or len(row)!=2:raise BadBook('invalid level')
            p,s=str(row[0]),str(row[1])
            try:
                if not math.isfinite(float(p)) or not math.isfinite(float(s)) or float(p)<=0 or float(s)<0:raise ValueError()
            except ValueError:raise BadBook('invalid price or size')
            if float(s)==0:book.pop(p,None)
            else:book[p]=s
    def checksum(self):
        asks=sorted(self.asks.items(),key=lambda x:float(x[0]))[:10]
        bids=sorted(self.bids.items(),key=lambda x:-float(x[0]))[:10]
        fmt=lambda xs:','.join(f'{p}:{s}' for p,s in xs)
        return zlib.crc32((fmt(asks)+'|'+fmt(bids)).encode('utf8')) & 0xffffffff
    def update(self,m):
        if m.get('type')!='ob_updates' or m.get('sy')!=self.symbol:raise BadBook('invalid symbol/channel')
        action=m.get('action')
        if action not in ('snapshot','update'):raise BadBook('invalid book action '+str(action))
        try:seq=int(m['seq']);expected=int(m['cs'])
        except (TypeError,ValueError,KeyError):raise BadBook('missing sequence/checksum')
        if action=='snapshot':self.asks={};self.bids={};self.seq=None
        elif self.seq is None or seq!=self.seq+1:
            raise BadBook(f'sequence gap previous={self.seq} current={seq}')
        self.apply(self.asks,m.get('a'));self.apply(self.bids,m.get('b'))
        if not self.asks or not self.bids:raise BadBook('empty book')
        if max(map(float,self.bids))>=min(map(float,self.asks)):raise BadBook('crossed book')
        actual=self.checksum()
        if actual!=expected:raise BadBook(f'checksum mismatch got={actual} expected={expected}')
        self.seq=seq
        return seq
    def checkpoint(self):
        return {'sequence':self.seq,'crc32':self.checksum(),
                'asks':sorted(self.asks.items(),key=lambda x:float(x[0])),
                'bids':sorted(self.bids.items(),key=lambda x:-float(x[0]))}


    def levels(self):
        return ([(float(p),float(q)) for p,q in sorted(self.bids.items(),key=lambda x:-float(x[0]))[:10]],
                [(float(p),float(q)) for p,q in sorted(self.asks.items(),key=lambda x:float(x[0]))[:10]])


import bisect, math, zlib


class IndexedSide:
    def __init__(self,book,sign):
        self.book=book;self.sign=sign;self.keys={};self.order=[];self.serial=0
        for p in book:self.insert(p)
    def insert(self,p):
        f=float(p)
        if not math.isfinite(f):raise BadBook('nonfinite price')
        k=(self.sign*f,self.serial,p);self.serial+=1
        self.keys[p]=k;bisect.insort(self.order,k)
    def remove(self,p):
        k=self.keys.pop(p,None)
        if k is not None:
            i=bisect.bisect_left(self.order,k);self.order.pop(i)
    def apply(self,changes):
        if not isinstance(changes,list):raise BadBook('invalid level array')
        for row in changes:
            if not isinstance(row,list) or len(row)!=2:raise BadBook('invalid level')
            p,s=str(row[0]),str(row[1])
            try:
                f,q=float(p),float(s)
                if not math.isfinite(f) or not math.isfinite(q) or f<=0 or q<0:raise ValueError()
            except ValueError:raise BadBook('invalid price or size')
            if q==0:
                self.remove(p);self.book.pop(p,None)
            else:
                if p not in self.book:self.insert(p)
                self.book[p]=s
    def top(self):
        return [(p,self.book[p]) for _,_,p in self.order[:10]]

class IndexedBook(DeltaBook):
    def __init__(self,symbol='BTCUSD'):
        super().__init__(symbol)
        self._ask=self._bid=None
        self._top=None
    def ensure(self):
        if self._ask is None or self._ask.book is not self.asks:self._ask=IndexedSide(self.asks,1)
        if self._bid is None or self._bid.book is not self.bids:self._bid=IndexedSide(self.bids,-1)
    def checksum(self):
        self.ensure()
        asks=self._ask.top();bids=self._bid.top()
        self._top=(bids,asks)
        fmt=lambda xs:','.join(f'{p}:{s}' for p,s in xs)
        return zlib.crc32((fmt(asks)+'|'+fmt(bids)).encode('utf8')) & 0xffffffff
    def update(self,m):
        if m.get('type')!='ob_updates' or m.get('sy')!=self.symbol:raise BadBook('invalid symbol/channel')
        action=m.get('action')
        if action not in ('snapshot','update'):raise BadBook('invalid book action '+str(action))
        try:seq=int(m['seq']);expected=int(m['cs'])
        except (TypeError,ValueError,KeyError):raise BadBook('missing sequence/checksum')
        if action=='snapshot':
            self.asks={};self.bids={};self.seq=None
        elif self.seq is None or seq!=self.seq+1:
            raise BadBook(f'sequence gap previous={self.seq} current={seq}')
        self._top=None
        self.ensure()
        self._ask.apply(m.get('a'));self._bid.apply(m.get('b'))
        if not self.asks or not self.bids:raise BadBook('empty book')
        if -self._bid.order[0][0]>=self._ask.order[0][0]:raise BadBook('crossed book')
        actual=self.checksum()
        if actual!=expected:raise BadBook(f'checksum mismatch got={actual} expected={expected}')
        self.seq=seq
        return seq
    def levels(self):
        if self._top is None:self.checksum()
        return tuple([(float(p),float(q)) for p,q in side] for side in self._top)


# Preserve the original class for strict parity tests and compatibility.
ReferenceDeltaBook=DeltaBook
DeltaBook=IndexedBook
