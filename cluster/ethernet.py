"""Wired test profiles. A negotiated link must match the declared port."""
from pathlib import Path


def add_link_option(parser):
    parser.add_argument('--expected-mbps', type=int, choices=(100, 1000), default=1000,
                        help='Expected full-duplex Ethernet speed (default 1000)')


def checked_mbps(record):
    """Historical gigabit traces lacked both the expectation and duplex fields."""
    actual = record.get('speed')
    if 'expected_mbps' not in record and 'duplex' not in record and actual == 1000:
        return 1000
    expected = record.get('expected_mbps')
    if (expected not in (100, 1000) or actual != expected or record.get('duplex') != 'full'):
        raise ValueError('Ethernet evidence missing or link differs from expected full-duplex speed')
    return expected


def with_link(record, expected_mbps):
    duplex = Path('/sys/class/net/eth0/duplex').read_text().strip().lower()
    result = dict(record, expected_mbps=expected_mbps, duplex=duplex)
    checked_mbps(result)
    return result
