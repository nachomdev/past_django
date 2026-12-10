"""Réplica del motor de "Time Ideal" (app Android: domain/merge/MergeEngine.kt).

El servidor no confía en el puntaje que manda la app: repite la partida del desafío del día a
partir del seed (la fecha) y de la lista de jugadas, y calcula el puntaje él mismo. Cualquier cambio
de reglas tiene que hacerse en los dos lados; el test TimeIdealReplayTests comparte un vector con
MergeEngineTest.matchesBackendReplay para detectar diferencias.
"""

import hashlib
from dataclasses import dataclass

SIZE = 4
CELLS = SIZE * SIZE
# 2^17 = 131.072, la ficha más alta que entra en 4x4: no hay tope en la práctica. La Lenda es el nivel
# 14 (16.384); del 15 al 17 la app sigue mostrando la Lenda con otro color.
MAX_LEVEL = 17
LENDA_LEVEL = 14
# Llenar el tablero hasta el máximo teórico lleva unas 120.000 jugadas.
MAX_HISTORY = 125000

MASK = (1 << 64) - 1
GOLDEN_GAMMA = 0x9E3779B97F4A7C15  # = -0x61c8864680b583eb en complemento a dos


def to_signed(x):
    x &= MASK
    return x - (1 << 64) if x >> 63 else x


def seed_of(key):
    """Primeros 8 bytes del SHA-256 como long con signo (ByteBuffer.getLong en Kotlin)."""
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big', signed=True)


def rng_next(state):
    s = (state + GOLDEN_GAMMA) & MASK
    z = s
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK
    return s, z ^ (z >> 31)


def rng_int(state, bound):
    s, v = rng_next(state)
    return s, (v >> 1) % bound


@dataclass
class Result:
    score: int
    moves: int
    best_level: int
    over: bool


def _lines(direction):
    r = range(SIZE)
    if direction == 'L':
        return [[k * SIZE + i for i in r] for k in r]
    if direction == 'R':
        return [[k * SIZE + i for i in reversed(r)] for k in r]
    if direction == 'U':
        return [[i * SIZE + k for i in r] for k in r]
    return [[i * SIZE + k for i in reversed(r)] for k in r]  # 'D'


LINES = {d: _lines(d) for d in 'UDLR'}


class Game:
    """Solo niveles (0 = vacío); los ids de fichas de la app no afectan el resultado."""

    def __init__(self, mode, seed_key):
        self.cells = [0] * CELLS
        self.rng = seed_of(f'{mode}|{seed_key}') & MASK
        self.score = 0
        self.moves = 0
        self._spawn()
        self._spawn()
        self.best_level = max(self.cells)
        self.over = False

    def _spawn(self):
        empties = [i for i, v in enumerate(self.cells) if v == 0]
        self.rng, pick = rng_int(self.rng, CELLS)
        self.rng, roll = rng_int(self.rng, 10)
        if empties:
            self.cells[empties[pick % len(empties)]] = 2 if roll == 0 else 1

    def move(self, direction):
        """Aplica la jugada; devuelve False si no movía nada (la app no la habría registrado)."""
        if self.over:
            return False
        out = [0] * CELLS
        gained = 0
        for line in LINES[direction]:
            tiles = [self.cells[i] for i in line if self.cells[i]]
            write = k = 0
            while k < len(tiles):
                a = tiles[k]
                if k + 1 < len(tiles) and tiles[k + 1] == a and a < MAX_LEVEL:
                    out[line[write]] = a + 1
                    gained += 1 << (a + 1)
                    k += 2
                else:
                    out[line[write]] = a
                    k += 1
                write += 1
        if out == self.cells:
            return False
        self.cells = out
        self.score += gained
        self.moves += 1
        self._spawn()
        self.best_level = max(self.best_level, max(self.cells))
        self.over = not self.can_move()
        return True

    def can_move(self):
        c = self.cells
        if 0 in c:
            return True
        for i, v in enumerate(c):
            if v >= MAX_LEVEL:
                continue
            if i % SIZE < SIZE - 1 and c[i + 1] == v:
                return True
            if i // SIZE < SIZE - 1 and c[i + SIZE] == v:
                return True
        return False

    def result(self):
        return Result(self.score, self.moves, self.best_level, self.over)


def replay_daily(date_iso, history):
    """Repite el desafío del día. ValueError si la historia no es una partida posible."""
    return replay('DAILY', date_iso, history)


def replay(mode, seed_key, history):
    """Repite una partida desde su seed. ValueError si la historia no es una partida posible."""
    if not isinstance(history, str) or not 0 < len(history) <= MAX_HISTORY or set(history) - set('UDLR'):
        raise ValueError('history inválida')
    game = Game(mode, seed_key)
    for n, d in enumerate(history):
        if not game.move(d):
            raise ValueError(f'jugada {n + 1} inválida')
    return game.result()
