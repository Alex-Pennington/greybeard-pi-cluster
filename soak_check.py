"""Five-minute deterministic four-worker check after station_check passes."""
import multiprocessing as mp
import time
import pilot
from station_check import emit, require, sample, status, parse_expected_mbps
from ethernet import with_link


def main():
    expected = parse_expected_mbps()
    emit(start=with_link(status(), expected), health=sample())
    table = list(pilot.tasks())
    start = time.monotonic()
    baseline = None
    count = 0
    with mp.Pool(4) as pool:
        while time.monotonic()-start < 300:
            job = pool.map_async(pilot.simulate, table, chunksize=1)
            while not job.ready():
                emit(seconds=round(time.monotonic()-start,2), health=sample())
                require(time.monotonic()-start < 330, 'timeout')
                job.wait(2)
            errors = job.get()
            if baseline is None:
                baseline = errors
            require(errors==baseline and not any(errors[:16]),'inconsistent results')
            count += 1
    emit(end=with_link(status(), expected), health=sample(), batches=count, seconds=round(time.monotonic()-start,2),
         errors=[sum(baseline[i:i+16]) for i in range(0,64,16)])


if __name__ == '__main__':
    main()
