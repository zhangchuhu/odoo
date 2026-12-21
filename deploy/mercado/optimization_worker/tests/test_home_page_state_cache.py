import unittest

class HomePageStateCacheTests(unittest.TestCase):
 def test_cache_bounds_rechecks_and_invalidation_observes_new_state(self):
  from optimization_worker.home_page_state_cache import HomePageStateCache
  now=[0.0];value=[None];calls=[]
  def read():calls.append(1);return value[0]
  cache=HomePageStateCache(read,interval=1,clock=lambda:now[0])
  self.assertIsNone(cache());value[0]=(2,0)
  self.assertIsNone(cache());self.assertEqual(len(calls),1)
  now[0]=1.1;self.assertEqual(cache(),(2,0));self.assertEqual(len(calls),2)
  value[0]=(3,0);cache.invalidate();self.assertEqual(cache(),(3,0));self.assertEqual(len(calls),3)
 def test_failed_read_is_not_cached(self):
  from optimization_worker.home_page_state_cache import HomePageStateCache
  calls=[]
  def fail():calls.append(1);raise ValueError('lease unavailable')
  cache=HomePageStateCache(fail)
  for _ in range(2):
   with self.assertRaises(ValueError):cache()
  self.assertEqual(len(calls),2)
