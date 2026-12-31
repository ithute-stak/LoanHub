"""Configuration-only regressions with entirely synthetic inputs."""
import base64
from hashlib import sha256
import json
import ssl
import unittest
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

from loanhub.customer_bootstrap import (
    AUDIENCE, CALLBACK, ISSUER, MODE, _manifest, _metadata_document,
    _jwks_document, _state_key, _public_key, _tls_context,
)
from loanhub.gateway import API, PUBLIC
from loanhub.test_staff_bootstrap import synthetic_ca
from loanhub.staff_bootstrap import _secret_fingerprints


class CustomerBootstrapValidation(unittest.TestCase):
    def setUp(self):
        self.company = uuid4()
        self.env = {"LOANHUB_BATLOKOA_COMPANY_ID": str(self.company)}
        self.plan = dict(version=1, mode=MODE, company_id=str(self.company),
            public_origin=PUBLIC, loanhub_origin=API, issuer=ISSUER,
            client_id=AUDIENCE, registered_callback=CALLBACK, registered_by_operator=True,
            issuer_metadata_reviewed=True, proof_of_borrower_link_reviewed=True,
            persistent_session_policy_reviewed=True, existing_link_exchange_reviewed=True,
            issuer_metadata_sha256="a"*64, approved_jwks_sha256="b"*64,
            loanhub_key_sha256="c"*64, database_ca_sha256="d"*64,
            expected_schema="private_customer", expected_role="private_customer_login",
            database_name="synthetic_registry", database_host="database-fixture.invalid", database_port=55432)
        self.metadata = dict(issuer=ISSUER, authorization_endpoint=ISSUER+"/authorize",
            token_endpoint=ISSUER+"/token", jwks_uri=ISSUER+"/keys",
            id_token_signing_alg_values_supported=["RS256"], response_types_supported=["code"],
            grant_types_supported=["authorization_code"], code_challenge_methods_supported=["S256"],
            token_endpoint_auth_methods_supported=["none"])

    def test_manifest_rejects_partial_foreign_or_unreviewed_configuration(self):
        self.assertEqual(_manifest(json.dumps(self.plan).encode(),self.company,self.env),self.plan)
        for field,value in (
            ("company_id",str(uuid4())),("version",True),("mode","write"),("issuer","https://foreign.invalid"),
            ("client_id","loanhub"),("registered_callback",PUBLIC+"/other"),("registered_by_operator",False),
            ("issuer_metadata_reviewed",1),("proof_of_borrower_link_reviewed",False),
            ("persistent_session_policy_reviewed",False),("existing_link_exchange_reviewed",False),
            ("public_origin",PUBLIC+"/"),("loanhub_origin","https://foreign.invalid"),("expected_role","pg_read_all_data"),
            ("expected_schema","x,public"),("database_name","postgres"),("database_host","localhost"),
            ("database_host","fixture.invalid,foreign.invalid"),("database_port",True),
            ("database_port",65536),("approved_jwks_sha256","short"),
        ):
            with self.subTest(field=field),self.assertRaises(ValueError):
                _manifest(json.dumps({**self.plan,field:value}).encode(),self.company,self.env)
        for wrong in ({**self.plan,"dsn":"postgresql://unapproved"}, {k:v for k,v in self.plan.items() if k!="mode"}):
            with self.assertRaises(ValueError):
                _manifest(json.dumps(wrong).encode(),self.company,self.env)
        for name in ("PGSERVICE","PGHOSTADDR","BATLOKOA_EMPLOYEE_PILOT_MODE","BATLOKOA_ATTENDANCE_MODE"):
            with self.assertRaises(ValueError):
                _manifest(json.dumps(self.plan).encode(),self.company,{**self.env,name:"unreviewed"})
        duplicate=json.dumps(self.plan).replace('"version": 1','"version": 1, "version": 1').encode()
        with self.assertRaises(ValueError):
            _manifest(duplicate,self.company,self.env)

    def test_metadata_ties_public_pkce_and_exact_paths_to_reviewed_hash(self):
        def check(value):
            raw=json.dumps(value).encode()
            return _metadata_document(raw,sha256(raw).hexdigest())
        self.assertEqual(check(self.metadata),self.metadata)
        for field,value in (
            ("issuer","https://other.invalid"),("token_endpoint",ISSUER+"/%74oken"),
            ("authorization_endpoint",ISSUER+"/x/../authorize"),("jwks_uri",ISSUER+"/keys?x=1"),
            ("jwks_uri",ISSUER+"/token"),("token_endpoint_auth_methods_supported",["client_secret_basic"]),
            ("code_challenge_methods_supported",["plain"]),("id_token_signing_alg_values_supported","RS256"),
            ("grant_types_supported",["client_credentials"]),("response_types_supported",[{}]),
            ("response_types_supported",["code","code"]),
        ):
            with self.subTest(field=field),self.assertRaises(ValueError):
                check({**self.metadata,field:value})
        raw=json.dumps(self.metadata).encode()
        with self.assertRaises(ValueError):
            _metadata_document(raw,"0"*64)

    def test_jwks_is_public_canonical_bounded_nonambiguous(self):
        private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        row=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
        row.update(kid="reviewed",alg="RS256",use="sig")
        def check(value):
            raw=json.dumps(value).encode()
            return _jwks_document(raw,sha256(raw).hexdigest())
        self.assertEqual(check({"keys":[row]}),{"keys":[row]})
        for bad in (
            [], [row,row], [row,{**row,"kid":"alias"}], [{**row,"d":"private"}],
            [{**row,"x5u":"https://foreign.invalid"}], [{**row,"n":row["n"]+"="}],
            [{**row,"kid":"path/secret"}], [{**row,"key_ops":["sign","verify"]}],
            [{**row,"use":"enc"}], [{**row,"kty":"EC"}],
        ):
            with self.assertRaises(ValueError):
                check({"keys":bad})
        raw=json.dumps({"keys":[row]}).encode()
        with self.assertRaises(ValueError):
            _jwks_document(raw,"0"*64)

    def test_state_and_loanhub_public_key_have_exact_format(self):
        key=bytes(range(32))
        self.assertEqual(_state_key(base64.urlsafe_b64encode(key)),key)
        for bad in (b"x"*44,base64.urlsafe_b64encode(key)+b"\n",base64.urlsafe_b64encode(key).rstrip(b"=")):
            with self.assertRaises(ValueError):
                _state_key(bad)
        private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        public=private.public_key()
        pem=public.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
        digest=sha256(public.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
        self.assertEqual(_public_key(pem,digest).public_numbers(),public.public_numbers())
        for bad in (pem+b"-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----\n",pem.replace(b"PUBLIC KEY",b"PRIVATE KEY")):
            with self.assertRaises(ValueError):
                _public_key(bad,digest)
        with self.assertRaises(ValueError):
            _public_key(pem,"0"*64)

    def test_async_tls_uses_only_reviewed_ca_and_hostname_validation(self):
        ca=synthetic_ca()
        # This local sandbox's Python may preseed its own CA. The actual
        # isolated CI factory case requires the success path with exact trust;
        # here verify fail-closed behavior if the runtime injected a CA.
        if ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).get_ca_certs(binary_form=True):
            with self.assertRaises(ValueError):
                _tls_context(ca,sha256(ca).hexdigest())
        else:
            context=_tls_context(ca,sha256(ca).hexdigest())
            self.assertIs(context.verify_mode,ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertGreaterEqual(context.minimum_version,ssl.TLSVersion.TLSv1_2)
            self.assertEqual(context.cert_store_stats(),{"x509":1,"crl":0,"x509_ca":1})
            self.assertEqual(context.get_ca_certs(binary_form=True),[ssl.PEM_cert_to_DER_cert(ca.decode("ascii"))])
        with self.assertRaises(ValueError):
            _tls_context(ca,"0"*64)
        expired=synthetic_ca(expired=True)
        with self.assertRaises(ValueError):
            _tls_context(expired,sha256(expired).hexdigest())


    def test_cross_portal_secret_equality_check_normalizes_key_encodings(self):
        key=bytes(range(32))
        ids=_secret_fingerprints(("synthetic-password",),(key,))
        for spelling in (base64.b64encode(key),base64.urlsafe_b64encode(key).rstrip(b"=")):
            self.assertTrue(ids & _secret_fingerprints((spelling.decode("ascii"),),()))
        self.assertTrue(ids & _secret_fingerprints((),(key,)))
        self.assertTrue(ids & _secret_fingerprints(("synthetic-password",),()))
        self.assertFalse(ids & _secret_fingerprints(("other-synthetic-password",),(b"x"*32,)))
