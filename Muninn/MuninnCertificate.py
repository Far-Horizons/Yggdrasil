# What is on a server's certificate, also when something is wrong with it: a self-signed or internal one never gets into the public
# logs, so its names can be new to us (decision HP10). Python itself only reads a certificate that passes its check, hence the
# cryptography library (HP6).
from Muninn.MuninnPage import plain
from Muninn.MuninnResults import Certificate, CertificateName
from common.domains import clean_name
from common.scope import in_scope
from cryptography import x509
from cryptography.x509.oid import ExtensionOID, NameOID
import hashlib
import warnings


def read(der: bytes) -> Certificate:
    """What it says; what can't be read is left out, with the reason. It comes from outside, so it can be anything."""
    sha256 = hashlib.sha256(der).hexdigest()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")         # it warns about every certificate that is a bit wrong
            one = x509.load_der_x509_certificate(der)
            subject, issuer = one.subject, one.issuer
            valid_from, valid_until = one.not_valid_before_utc.date().isoformat(), one.not_valid_after_utc.date().isoformat()
            subject_text, issuer_text = plain(subject.rfc4514_string()), plain(issuer.rfc4514_string())
    except Exception as error:      # whatever a library can make of nonsense: this certificate isn't worth a run
        return Certificate(sha256, problem=f"it can't be read ({type(error).__name__})")
    names, problem = [str(attribute.value) for attribute in subject.get_attributes_for_oid(NameOID.COMMON_NAME)], None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            names += one.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        pass
    except Exception as error:
        problem = f"its list of names can't be read ({type(error).__name__})"
    # a common name is often a person or a product: only what looks like a host's name counts
    hosts = dict.fromkeys(plain(name).lower() for name in names if clean_name(name) is not None and "." in name)
    return Certificate(sha256, tuple(hosts), subject_text, issuer_text, valid_from, valid_until, self_signed=subject == issuer, problem=problem)


def names_in_scope(certificates: list[Certificate], scope: list[str], exclude: list[str] | None) -> list[CertificateName]:
    """The names for Huginn, each once per kind (itself, or a wildcard above it), with the widest span of its certificates."""
    found: dict[tuple[str, bool], tuple[str | None, str | None]] = {}
    for certificate in certificates:
        for raw in certificate.names:
            name, wildcard = clean_name(raw)
            if not in_scope(name, scope, exclude):
                continue
            start, end = found.get((name, wildcard), (None, None))
            found[name, wildcard] = (min(filter(None, (start, certificate.valid_from)), default=None), max(filter(None, (end, certificate.valid_until)), default=None))
    return [CertificateName(name, wildcard, *found[name, wildcard]) for name, wildcard in sorted(found)]
