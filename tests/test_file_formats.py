import dns.rdatatype
from Charon.CharonIO import READS_RESOLVED_UP_TO, read_huginn_result
from Charon.CharonIO import RESOLVED_FORMAT as CHARON_READS_FORMAT
from Huginn.HuginnIO import RESOLVED_FORMAT, RESOLVED_FORMAT_VERSION, write_result
from Huginn.HuginnResults import DanglingDomain, DNSRecord, NameSource, ResolverResult

# The modules agree on their files only through the files themselves (decision S5; Charon imports nothing from Huginn).
# These tests keep writer and reader in step: a format version raised in Huginn without teaching Charon to read it
# fails here, instead of in a real run.


def test_charon_reads_the_format_huginn_writes_up_to_its_current_version():
    assert CHARON_READS_FORMAT == RESOLVED_FORMAT
    assert RESOLVED_FORMAT_VERSION <= READS_RESOLVED_UP_TO


def test_a_resolved_json_huginn_writes_is_read_by_charon(tmp_path):
    # the real writer and the real reader, with one dangling name in between
    path = tmp_path / "resolved.json"
    cname = DNSRecord(owner="old.example.com", rtype=dns.rdatatype.RdataType.CNAME, value="gone.example.net")
    write_result(ResolverResult(resolved=[], exist_without_ip=[], wildcards={}, failed=[],
                                dangling=[DanglingDomain(name="old.example.com", source=NameSource.INPUT, records=[cname],
                                                         target="gone.example.net")]), path)
    result = read_huginn_result(path)
    assert result.format_version == RESOLVED_FORMAT_VERSION
    assert [(c.name, c.target) for c in result.candidates] == [("old.example.com", "gone.example.net")]
