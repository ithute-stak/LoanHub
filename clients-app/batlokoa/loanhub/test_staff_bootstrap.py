"""Pure offline mount and registration validation with synthetic material."""
import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from loanhub.gateway import API, PUBLIC
from loanhub.staff_bootstrap import (
    MODE, _ambient, _ca, _key_ring, _manifest, _mount_fd, _password, _read, _sealed_ca_path,
)


def synthetic_ca(*, ca=True, expired=False):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic private review only")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(days=3))
            .not_valid_after(now-timedelta(days=1) if expired else now+timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


class StaffBootstrapValidation(unittest.TestCase):
    def test_loopback_review_records_ignore_non_address_and_keep_mixed_mappings(self):
        from loanhub.tls_review_material import host_records
        raw = """127.0.0.1 fixture-ok fixture-alt
# ignored comment
runner-host.invalid not-a-valid-record
::1 ipv6-a ipv6-b
192.0.2.12 fixture-ok
"""
        records = host_records(raw)
        self.assertEqual(records["fixture-ok"], {"127.0.0.1", "192.0.2.12"})
        self.assertEqual(records["fixture-alt"], {"127.0.0.1"})
        self.assertEqual(records["ipv6-a"], {"::1"})
        self.assertNotIn("not-a-valid-record", records)

    def setUp(self):
        self.company = uuid4()
        self.env = {"LOANHUB_BATLOKOA_COMPANY_ID":str(self.company)}
        self.plan = dict(version=1, mode=MODE, company_id=str(self.company),
            public_origin=PUBLIC, loanhub_origin=API, loanhub_key_sha256="a"*64,
            expected_schema="synthetic_schema", expected_role="synthetic_login",
            staff_identity_reviewed=True, persistent_session_policy_reviewed=True,
            client_directory_reviewed=False, identity_review_reviewed=False,
            database_host="private-fixture.invalid", database_port=5432,
            database_name="synthetic_staff", database_ca_sha256="b"*64)

    def test_reviewed_manifest_requires_exact_scope_and_endpoint(self):
        plan, host, port, name, digest = _manifest(json.dumps(self.plan).encode(), self.company, self.env)
        self.assertEqual((plan.company,host,port,name,digest),
            (self.company,"private-fixture.invalid",5432,"synthetic_staff","b"*64))
        for key, value in (
            ("company_id", str(uuid4())), ("mode","attendance"), ("version",True),
            ("public_origin",PUBLIC+"/"), ("loanhub_origin","https://other.invalid"),
            ("expected_role","pg_read_all_data"), ("expected_schema","pg_temp"),
            ("expected_schema","staff,public"), ("database_name","postgres"),
            ("database_host","localhost"), ("database_host","127.0.0.1"),
            ("database_host","private-fixture.invalid,other.invalid"),
            ("database_host","private-fixture.invalid/anything"), ("database_port",True),
            ("database_port",0), ("database_ca_sha256","wrong"),
            ("staff_identity_reviewed",False), ("persistent_session_policy_reviewed",1),
        ):
            with self.subTest(field=key), self.assertRaises(ValueError):
                _manifest(json.dumps({**self.plan,key:value}).encode(),self.company,self.env)
        with self.assertRaises(ValueError):
            _manifest(json.dumps({**self.plan,"dsn":"not-reviewed"}).encode(),self.company,self.env)
        with self.assertRaises(ValueError):
            _manifest(json.dumps(self.plan).replace('"version": 1','"version": 1, "version": 1').encode(),
                      self.company,self.env)

    def test_ambient_libpq_configuration_is_denied(self):
        _ambient(self.env)
        for name in ("PGHOSTADDR","PGSERVICE","PGSSLMODE","PGOPTIONS","PGPASSFILE","PGPASSWORD"):
            with self.assertRaises(ValueError):
                _ambient({**self.env,name:"unreviewed"})
        with self.assertRaises(ValueError):
            _manifest(json.dumps(self.plan).encode(), self.company,
                      {**self.env,"BATLOKOA_ATTENDANCE_MODE":"reviewed_production"})

    def test_key_ring_is_canonical_and_distinct(self):
        material = base64.b64encode(bytes(range(32))).decode()
        self.assertEqual(_key_ring(json.dumps(dict(active_key_id="fixture",keys={"fixture":material})).encode()),
                         ("fixture",{"fixture":bytes(range(32))}))
        for value in (
            dict(active_key_id="fixture",keys={"fixture":material,"duplicate":material}),
            dict(active_key_id="missing",keys={"fixture":material}),
            dict(active_key_id="fixture",keys={"fixture":"x"*44}),
            dict(active_key_id="fixture",keys={"fixture":material+"\n"}),
            dict(active_key_id="fixture",keys={"fixture":material},extra="bad"),
        ):
            with self.assertRaises(ValueError):
                _key_ring(json.dumps(value).encode())
        with self.assertRaises(ValueError):
            _key_ring(b'{"active_key_id":"a","keys":{"a":"bad","a":"bad"}}')

    def test_password_is_literal_and_has_no_ambiguous_whitespace(self):
        self.assertEqual(_password(b"a"*32),"a"*32)
        for value in (b"a"*31,b"a"*33+b"\n",b"a"*32+b" ",b"x"*513):
            with self.assertRaises(ValueError):
                _password(value)

    def test_mount_denies_symlinks_insecure_modes_and_nonregular_files(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as other:
            root = Path(directory)
            value = Path(other)/"fixture"
            value.write_bytes(b"synthetic")
            value.chmod(0o600)
            name = root/"registration.json"
            with _mount_fd(root) as fd:
                name.symlink_to(value)
                with self.assertRaises(ValueError):
                    _read(fd,name.name)
                name.unlink()
                os.link(value,name)
                with self.assertRaises(ValueError):
                    _read(fd,name.name)
                name.unlink()
                os.mkfifo(name,0o600)
                with self.assertRaises(ValueError):
                    _read(fd,name.name)
                name.unlink()
                name.write_bytes(b"synthetic")
                name.chmod(0o644)
                with self.assertRaises(ValueError):
                    _read(fd,name.name)
                name.chmod(0o600)
                self.assertEqual(_read(fd,name.name),b"synthetic")
                name.write_bytes(b"x"*8193)
                with self.assertRaises(ValueError):
                    _read(fd,name.name)
            link=Path(other)/"mount"
            link.symlink_to(root, target_is_directory=True)
            with self.assertRaises(ValueError), _mount_fd(link):
                pass
            root.chmod(0o755)
            with self.assertRaises(ValueError), _mount_fd(root):
                pass
            root.chmod(0o700)

    def test_ca_is_the_reviewed_current_ca_bundle_only(self):
        raw=synthetic_ca()
        _ca(raw,sha256(raw).hexdigest())
        with self.assertRaises(ValueError):
            _ca(raw,"0"*64)
        for bad in (synthetic_ca(ca=False),synthetic_ca(expired=True),
                    raw+b"-----BEGIN PRIVATE KEY-----\nnot-a-key\n-----END PRIVATE KEY-----\n"):
            with self.assertRaises(ValueError):
                _ca(bad,sha256(bad).hexdigest())

    def test_ca_snapshot_is_sealed_and_removed_after_connection_boundary(self):
        import fcntl
        raw=synthetic_ca()
        if not all(hasattr(fcntl,name) for name in ("F_ADD_SEALS","F_GET_SEALS","F_SEAL_WRITE",
                "F_SEAL_GROW","F_SEAL_SHRINK","F_SEAL_SEAL")):
            # The local packaged Python may lack Linux seal constants. Do
            # not provide a mutable fallback. The SDK/CI physical-driver
            # rehearsal requires the actual successful sealed path.
            with self.assertRaises(ValueError):
                with _sealed_ca_path(raw,sha256(raw).hexdigest()):
                    self.fail("Unsealed fallback opened")
            return
        with _sealed_ca_path(raw,sha256(raw).hexdigest()) as path:
            self.assertEqual(Path(path).read_bytes(),raw)
            descriptor=os.open(path,os.O_RDONLY)
            try:
                seals=fcntl.fcntl(descriptor,fcntl.F_GET_SEALS)
                required=fcntl.F_SEAL_WRITE|fcntl.F_SEAL_GROW|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_SEAL
                self.assertEqual(seals & required,required)
                # Opening read/write may be denied by the mode; if allowed,
                # even that descriptor cannot modify/truncate the sealed bytes.
                with self.assertRaises(OSError):
                    writable=os.open(path,os.O_WRONLY)
                    try:
                        os.write(writable,b"changed")
                    finally:
                        os.close(writable)
                self.assertEqual(Path(path).read_bytes(),raw)
                with self.assertRaises(OSError):
                    os.chmod(path,0o600)
                    try:
                        os.truncate(path,0)
                    finally:
                        os.chmod(path,0o400)
                self.assertEqual(Path(path).read_bytes(),raw)
            finally:
                os.close(descriptor)
        self.assertFalse(Path(path).exists())
        with self.assertRaises(ValueError):
            with _sealed_ca_path(raw,"0"*64):
                self.fail("Unapproved CA snapshot opened")
