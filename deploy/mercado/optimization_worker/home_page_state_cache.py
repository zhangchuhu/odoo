"""Short-lived cache for read-side homepage progress; never authorizes writes."""
import time

class HomePageStateCache:
    def __init__(self,read,*,interval=1.0,clock=time.monotonic):
        if not callable(read) or not callable(clock) or not 0<interval<=2:raise ValueError('Invalid state cache')
        self.read,self.interval,self.clock=read,interval,clock
        self.invalidate()

    def invalidate(self):
        self._expires=None

    def __call__(self):
        now=self.clock()
        if self._expires is not None and now<self._expires:return self._value
        self.invalidate()
        value=self.read()
        self._value=value;self._expires=self.clock()+self.interval
        return value
