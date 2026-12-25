import datetime
import hashlib
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from Muninn.MuninnCertificate import names_in_scope, read
from Muninn.MuninnResults import Certificate, CertificateName

KEY = ec.generate_private_key(ec.SECP256R1())


def made(common="www.example.com", names=("www.example.com",), issuer="Example CA", start="2026-01-01", end="2027-01-01", others=()):
    def called(text):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])
    when = [datetime.datetime.fromisoformat(day) for day in (start, end)]
    one = x509.CertificateBuilder().subject_name(called(common)).issuer_name(called(issuer)).public_key(KEY.public_key()).serial_number(1).not_valid_before(when[0]).not_valid_after(when[1])
    if names or others:
        one = one.add_extension(x509.SubjectAlternativeName([x509.DNSName(name) for name in names] + list(others)), critical=False)
    return one.sign(KEY, hashes.SHA256()).public_bytes(serialization.Encoding.DER)


def test_what_is_on_a_certificate():
    der = made(names=["WWW.example.com", "*.lab.example.com", "www.example.org"], others=[x509.RFC822Name("me@example.com")])
    assert read(der) == Certificate(hashlib.sha256(der).hexdigest(), ("www.example.com", "*.lab.example.com", "www.example.org"), "CN=www.example.com", "CN=Example CA", "2026-01-01", "2027-01-01", False, None)


def test_one_that_signed_itself():
    assert read(made(issuer="www.example.com")).self_signed


@pytest.mark.parametrize("common, names, hosts", [("old.example.com", (), ("old.example.com",)), ("Our Router", ("a.example.com",), ("a.example.com",)), ("localhost", (), ()), ("a.example.com", ("a.example.com", "b.example.com"), ("a.example.com", "b.example.com"))])
def test_the_common_name_counts_when_it_is_a_hosts_name(common, names, hosts):
    assert read(made(common, names)).names == hosts


def test_text_a_terminal_would_act_on_is_left_out():
    assert read(made("x\x1b[31m")).subject == "CN=x[31m"


@pytest.mark.parametrize("der", [b"", b"nonsense", b"\x30\x82\xff\xff" + b"\x00" * 50, made()[:200]])
def test_nonsense_never_ends_a_run(der):
    one = read(der)
    assert one.sha256 == hashlib.sha256(der).hexdigest() and "can't be read" in one.problem and one.names == ()


def test_a_broken_list_of_names_leaves_the_rest():
    der = made(names=["zzzzzzzz.example.com"])
    broken = der.replace(b"\x82\x14zzzzzzzz", b"\x82\x74zzzzzzzz")
    assert broken != der
    one = read(broken)
    assert one.problem is not None and one.sha256 == hashlib.sha256(broken).hexdigest()


def test_names_for_huginn_are_in_scope_and_once_each():
    certificates = [Certificate("a", ("www.example.com", "*.lab.example.com", "www.example.org", "x.corp.example.com"), valid_from="2026-02-01", valid_until="2026-06-01"),
                    Certificate("b", ("www.example.com", "lab.example.com"), valid_from="2026-01-01", valid_until="2027-01-01"), Certificate("c", ("www.example.com",))]
    assert names_in_scope(certificates, ["*.example.com"], ["*.corp.example.com"]) == [
        CertificateName("lab.example.com", False, "2026-01-01", "2027-01-01"), CertificateName("lab.example.com", True, "2026-02-01", "2026-06-01"), CertificateName("www.example.com", False, "2026-01-01", "2027-01-01")]
