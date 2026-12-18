"""Retained-mode drawing on a Tk canvas.

Tk 9.0 keeps about 80 bytes of native memory for every canvas item that is
created and deleted (images excepted), so a view redrawn from scratch every
second grows by gigabytes over days. ``CanvasPool`` keeps the drawing code's
immediate-mode style (``delete('all')`` then ``create_*``) but reuses items
between frames: the n-th item of a given kind and option set is moved and
reconfigured instead of recreated. Unused items are hidden, so memory is
bounded by the busiest frame.
"""

KINDS = ('arc', 'image', 'line', 'oval', 'polygon', 'rectangle', 'text')


def _flatten(coords):
    flat = []
    for value in coords:
        if isinstance(value, (list, tuple)):
            flat.extend(_flatten(value))
        else:
            flat.append(value)
    return flat


class CanvasPool:
    def __init__(self, canvas):
        self.canvas = canvas
        self.pools = {}
        self.used = {}
        self.order = []
        self.previous_order = []
        self.created = 0

    def __getattr__(self, name):
        # Everything else (bind, grid, winfo_*, itemconfigure, ...) is the canvas.
        return getattr(self.canvas, name)

    def delete(self, *items):
        if items == ('all',):
            self.used, self.order = {}, []
            return
        self.canvas.delete(*items)

    def _item(self, kind, coords, options):
        # tkinter drops None values; key on what is actually applied, so an
        # option set by an earlier use is never left behind on a reused item.
        options = {key: value for key, value in options.items() if value is not None}
        key = (kind, tuple(sorted(options)))
        pool = self.pools.setdefault(key, [])
        index = self.used.get(key, 0)
        self.used[key] = index + 1
        if index < len(pool):
            item = pool[index]
            self.canvas.coords(item, *_flatten(coords))
            self.canvas.itemconfigure(item, state='normal', **options)
        else:
            item = getattr(self.canvas, 'create_' + kind)(*coords, **options)
            pool.append(item)
            self.created += 1
        self.order.append(item)
        return item

    def end(self):
        """Hide what this frame did not draw and restore its stacking order."""
        for key, pool in self.pools.items():
            # Tk re-resolves an image item's image on every configure: a hidden
            # item must drop its image, which the view may already have freed.
            hidden = {'state': 'hidden', 'image': ''} if key[0] == 'image' else {'state': 'hidden'}
            for item in pool[self.used.get(key, 0):]:
                self.canvas.itemconfigure(item, **hidden)
        if self.order != self.previous_order:
            for item in self.order:
                self.canvas.tag_raise(item)
            self.previous_order = list(self.order)

    def items(self):
        return sum(len(pool) for pool in self.pools.values())


def _factory(kind):
    def create(self, *coords, **options):
        return self._item(kind, coords, options)
    create.__name__ = 'create_' + kind
    return create


for _kind in KINDS:
    setattr(CanvasPool, 'create_' + _kind, _factory(_kind))
