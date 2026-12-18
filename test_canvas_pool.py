import unittest

from canvas_pool import CanvasPool


class FakeCanvas:
    def __init__(self):
        self.next_id, self.items, self.raised = 1, {}, []

    def _create(self, kind, coords, options):
        item, self.next_id = self.next_id, self.next_id + 1
        self.items[item] = {'kind': kind, 'coords': list(coords), **options}
        return item

    def create_rectangle(self, *coords, **options):
        return self._create('rectangle', coords, options)

    def create_text(self, *coords, **options):
        return self._create('text', coords, options)

    def create_image(self, *coords, **options):
        return self._create('image', coords, options)

    def coords(self, item, *coords):
        self.items[item]['coords'] = list(coords)

    freed = ()

    def itemconfigure(self, item, **options):
        current = self.items[item]
        if 'image' in options and current['kind'] != 'image':
            raise ValueError('unknown option "-image"')
        if current['kind'] == 'image' and options.get('image', current.get('image')) in self.freed:
            raise ValueError(f'image "{current.get("image")}" does not exist')
        current.update(options)

    def tag_raise(self, item):
        self.raised.append(item)

    def winfo_width(self):
        return 640


class CanvasPoolTests(unittest.TestCase):
    def frame(self, pool, labels):
        pool.delete('all')
        for index, label in enumerate(labels):
            pool.create_rectangle(index, 0, index + 1, 1, fill='#111111')
            pool.create_text(index, 0, text=label, anchor='w')
        pool.end()

    def test_steady_frames_reuse_items_instead_of_creating_them(self):
        canvas = FakeCanvas()
        pool = CanvasPool(canvas)
        self.frame(pool, ['a', 'b', 'c'])
        self.assertEqual(pool.created, 6)
        for frame in range(50):
            self.frame(pool, [f'x{frame}', 'b', 'c'])
        self.assertEqual(pool.created, 6, 'Redrawing must not create Tk items')
        texts = [item for item in canvas.items.values() if item['kind'] == 'text']
        self.assertEqual(texts[0]['text'], 'x49')

    def test_unused_items_are_hidden_and_restored(self):
        canvas = FakeCanvas()
        pool = CanvasPool(canvas)
        self.frame(pool, ['a', 'b', 'c'])
        self.frame(pool, ['a'])
        states = [item.get('state') for item in canvas.items.values()]
        self.assertEqual(states.count('hidden'), 4)
        self.frame(pool, ['a', 'b'])
        self.assertEqual(pool.created, 6)
        self.assertEqual([item.get('state') for item in canvas.items.values()].count('hidden'), 2)

    def test_option_sets_never_leak_between_reuses(self):
        canvas = FakeCanvas()
        pool = CanvasPool(canvas)
        pool.delete('all')
        dashed = pool.create_rectangle(0, 0, 1, 1, dash=(2, 2))
        pool.end()
        pool.delete('all')
        plain = pool.create_rectangle(0, 0, 1, 1, dash=None)
        pool.end()
        self.assertNotEqual(dashed, plain, 'A dashed item must not be reused for an undashed one')
        self.assertNotIn('dash', canvas.items[plain])

    def test_stacking_order_is_restored_only_when_it_changes(self):
        canvas = FakeCanvas()
        pool = CanvasPool(canvas)
        self.frame(pool, ['a', 'b'])
        first = list(canvas.raised)
        self.frame(pool, ['a', 'b'])
        self.assertEqual(canvas.raised, first, 'An unchanged frame needs no restacking')
        pool.delete('all')
        pool.create_text(0, 0, text='top', anchor='w')
        pool.create_rectangle(0, 0, 1, 1, fill='#111111')
        pool.end()
        self.assertGreater(len(canvas.raised), len(first))

    def test_other_attributes_reach_the_canvas(self):
        pool = CanvasPool(FakeCanvas())
        self.assertEqual(pool.winfo_width(), 640)


class FreedImageTests(unittest.TestCase):
    def test_hidden_image_items_drop_their_image(self):
        canvas = FakeCanvas()
        pool = CanvasPool(canvas)
        pool.delete('all')
        item = pool.create_image(1, 1, image='pyimage7')
        pool.end()
        pool.delete('all')
        canvas.freed = {'pyimage7'}  # the view dropped its frames
        pool.end()  # would raise in Tk if the hidden item kept pyimage7
        self.assertEqual(canvas.items[item]['state'], 'hidden')
        self.assertEqual(canvas.items[item]['image'], '')
        pool.delete('all')
        self.assertEqual(pool.create_image(2, 2, image='pyimage8'), item, 'Reused with the new image')
        self.assertEqual(canvas.items[item]['image'], 'pyimage8')

    def test_other_kinds_never_receive_an_image_option(self):
        canvas = FakeCanvas()
        pool = CanvasPool(canvas)
        pool.delete('all')
        pool.create_rectangle(0, 0, 1, 1, fill='red')
        pool.create_image(1, 1, image='a', anchor='nw')
        pool.end()
        pool.delete('all')
        canvas.freed = {'a'}
        pool.end()
        pool.delete('all')
        pool.create_image(3, 3, image='b', anchor='nw')  # reuse with extra options after a free
        pool.end()


if __name__ == '__main__':
    unittest.main()
