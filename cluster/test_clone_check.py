"""All data is synthetic. No devices, SSH connections or actual keys are needed."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import clone_check


class Example:
    def __init__(self):
        unit = 'regenerate_ssh_host_keys.service'
        target = '/usr/lib/systemd/system/' + unit
        self.files = {
            '/etc/machine-id': b'uninitialized\n',
            '/etc/systemd/system/sysinit.target.wants/' + unit:
                b'Type: symlink\nFast link dest: "' + target.encode() + b'"',
            target: b'Type: regular',
        }
        self.dirs = {'/etc/ssh': {b'sshd_config'}}
        self.config = {
            'user-data': """#cloud-config
preserve_hostname: true
disable_root: true
ssh_pwauth: false
users:
  - name: tester
    lock_passwd: true
    ssh_authorized_keys: [placeholder]
""",
            'meta-data': 'dsmode: local\n',
            'network-config': 'version: 2\nethernets: {eth0: {dhcp4: true}}\n',
            'cmdline.txt': 'rootwait\n',
            'config.txt': '[all]\ndtoverlay=gpio-shutdown,gpio_pin=21\n',
        }

    def root(self, op, path):
        return self.files.get(path)

    def entries(self, path):
        return self.dirs.get(path, set())

    def boot(self, name):
        return self.config[name]


class CloneCheck(unittest.TestCase):
    def test_stock_example_is_exact_and_single(self):
        image = Example()
        path = '/usr/share/doc/cloud-init/examples/cloud-config-ansible-managed.txt'
        payload = clone_check.base64.b64encode(b'openssh-key-v1\0dummy')
        doc = b'example ' + payload + b' end'
        image.files[path] = doc
        self.assertTrue(clone_check.has_key_data(image, doc))
        with patch("clone_check.hashlib.sha256") as sha:
            sha.return_value.hexdigest.return_value = (
                "d52229ed4e7fac5c7d82a1c61b616ce8ce52e8750ebc6c3ceb8af119eafd90ec")
            self.assertFalse(clone_check.has_key_data(image, b'padding' + doc))
            self.assertTrue(clone_check.has_key_data(image, b'padding' + doc + payload))
            self.assertTrue(clone_check.has_key_data(image, payload + doc))
            self.assertTrue(clone_check.has_key_data(image, doc[:-1] + b'X'))

    def test_release_checks_discarded_blocks_and_growth(self):
        image = Example()
        unit = '/etc/systemd/system/pishrink-expand.service'
        script = '/usr/local/sbin/pishrink-expand.sh'
        with tempfile.TemporaryFile() as f:
            f.write(b'X' * 8192)
            f.flush()
            self.assertIn('PiShrink expansion service unconfirmed', clone_check.released(image, f))
            image.files['/etc/systemd/system/sysinit.target.wants/pishrink-expand.service'] = unit.encode()
            image.files[unit] = ('ExecStart=' + script).encode()
            image.files[script] = b'Type: regular'
            self.assertEqual([], clone_check.released(image, f))
            image.files['/var/swap'] = b'Type: regular'
            self.assertIn('pilot swap file present', clone_check.released(image, f))
            del image.files['/var/swap']
            f.seek(4092)
            f.write(clone_check.base64.b64encode(b'openssh-key-v1\0dummy'))
            f.flush()
            self.assertEqual(['OpenSSH private key payload remains in image'],
                             clone_check.released(image, f))

    def test_partition_bounds(self):
        sector = bytearray(512)
        sector[510:] = b'\x55\xaa'
        struct.pack_into('<B3xII', sector, 450, 12, 16, 30)
        struct.pack_into('<B3xII', sector, 466, 131, 46, 54)
        self.assertEqual(clone_check.offsets(sector, 51200), (8192, 23552))
        self.assertRaises(ValueError, clone_check.offsets, sector, 51199)
        struct.pack_into('<I', sector, 470, 44)
        self.assertRaises(ValueError, clone_check.offsets, sector, 51200)
        self.assertRaises(ValueError, clone_check.offsets, sector[:500], 51200)

    def test_non_regular_inputs_and_truncation(self):
        with tempfile.TemporaryDirectory() as d, patch('clone_check.subprocess.run') as run:
            folder = Path(d)
            (folder/'file').write_bytes(b'bad header')
            (folder/'link').symlink_to(folder/'file')
            os.mkfifo(folder/'pipe')
            for p in (folder, folder/'link', folder/'pipe', folder/'file'):
                self.assertRaises(ValueError, clone_check.inspect, p)
            run.assert_not_called()

    def test_first_boot(self):
        image = Example()
        self.assertEqual(clone_check.check(image), [])
        for value in (b'', b'0' * 32, b'uninitialized-but-wrong\n'):
            image.files['/etc/machine-id'] = value
            self.assertTrue(clone_check.check(image))
        del image.files['/etc/machine-id']
        self.assertEqual(clone_check.check(image), [])
        image.files['/var/lib/dbus/machine-id'] = b'Type: regular'
        self.assertTrue(clone_check.check(image))

    def test_saved_state(self):
        for path in ('/var/lib/cloud', '/var/log/journal', '/var/lib/dhcp', '/etc/netplan',
                     '/etc/NetworkManager/system-connections', '/var/lib/NetworkManager',
                     '/etc/systemd/system/regenerate_ssh_host_keys.service.d'):
            image = Example()
            image.dirs[path] = {b'old-state'}
            self.assertTrue(clone_check.check(image), path)
        for path in ('/var/lib/systemd/random-seed', '/etc/hostname'):
            image = Example()
            image.files[path] = b'old-state'
            self.assertTrue(clone_check.check(image), path)

    def test_host_key_and_first_boot_unit(self):
        image = Example()
        image.dirs['/etc/ssh'].add(b'ssh_host_ed25519_key')
        self.assertIn("SSH host keys present", clone_check.check(image))
        image.files.pop('/usr/lib/systemd/system/regenerate_ssh_host_keys.service')
        self.assertIn("stock SSH first-boot unit unconfirmed", clone_check.check(image))

    def test_config_flags_do_not_echo_input(self):
        for field, setting in [('meta-data', 'local-hostname: private-label'),
                               ('user-data', 'ssh_keys: private-label'),
                               ('user-data', 'password: private-label'),
                               ('cmdline.txt', 'ip=private-label'),
                               ('network-config', 'extra: private-label')]:
            image = Example()
            image.config[field] += setting
            flags = clone_check.check(image)
            self.assertTrue(flags, setting)
            self.assertNotIn('private-label', str(flags))

    def test_shutdown_overlay(self):
        for value in ('', '#dtoverlay=gpio-shutdown,gpio_pin=21',
                      'dtoverlay=gpio-shutdown,gpio_pin=2',
                      'dtoverlay=gpio-shutdown,gpio_pin=21,gpio_pin=3',
                      'dtoverlay=gpio-shutdown,gpio_pin=21\ndtoverlay=gpio-shutdown'):
            image = Example()
            image.config['config.txt'] = value
            self.assertTrue(clone_check.check(image))

    def test_bad_configuration_stays_private(self):
        output = io.StringIO()
        with patch('sys.argv', ['clone_check', 'fixture.img']), redirect_stdout(output), \
                patch('clone_check.inspect', side_effect=ValueError('private-label')):
            self.assertEqual(clone_check.main(), 2)
        self.assertNotIn("private-label", output.getvalue())
