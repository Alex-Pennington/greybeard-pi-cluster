"""Frozen paired design for Phase 3. Both lanes get precisely the same cases."""
def cases():
    yield "smoke/2400L/clean/100", "2400L", "clean", 100
    for i, mode in enumerate(("4800S", "2400L", "150L", "300L")):
        for j, profile in enumerate(("clean", "awgn", "bad", "fade", "stress")):
            for rep in range(12 if j >= 3 else 2):
                seed = 720000 + 1000*i + 100*j + rep
                yield f"{mode}/{profile}/{seed}", mode, profile, seed
