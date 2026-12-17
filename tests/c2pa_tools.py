"""테스트용: C2PA 서명에 쓸 인증서를 만들고, 이미지에 C2PA 매니페스트를 붙여 서명한다.

실제 서비스는 서명하지 않는다(검증만 한다). 검증을 시험하려면 서명된 파일이 필요해서 테스트 안에서 만든다.
인증서는 시험할 때마다 새로 만드는 것이라 어디에도 믿을 만한 것으로 올라 있지 않다. 그래서
"신뢰 목록에 있는 서명자"는 이 시험용 CA를 신뢰 목록으로 준 검증기로 흉내 낸다.
"""
from __future__ import annotations

import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import c2pa
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

AI_SOURCE = "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"


@dataclass(frozen=True)
class Signer:
    """시험용 CA 하나와, 그 CA가 내준 서명 인증서 하나."""

    ca_pem: str  # 신뢰 목록에 넣을 CA 인증서
    chain_pem: str  # 서명에 함께 싣는 인증서들 (서명 인증서, CA 순)
    leaf_pem: str  # 서명 인증서만
    key_pem: bytes  # 서명 인증서의 개인 키
    organization: str


def make_signer(organization: str = "시험용 서명 회사", *, valid_days: int = 30, start: datetime | None = None) -> Signer:
    start = start or datetime.now(UTC) - timedelta(days=1)
    end = start + timedelta(days=valid_days)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
        x509.NameAttribute(NameOID.COMMON_NAME, f"{organization} 시험용 루트 CA"),
    ])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start - timedelta(days=1))
        .not_valid_after(end + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
            x509.NameAttribute(NameOID.COMMON_NAME, f"{organization} 서명 인증서"),
        ]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        # C2PA 서명 인증서는 "문서 서명"이나 "이메일 보호" 같은 정해진 용도를 가져야 한다.
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    def pem(cert: x509.Certificate) -> str:
        return cert.public_bytes(serialization.Encoding.PEM).decode()

    return Signer(
        ca_pem=pem(ca),
        chain_pem=pem(leaf) + pem(ca),
        leaf_pem=pem(leaf),
        key_pem=leaf_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        organization=organization,
    )


def sign_image(
    data: bytes,
    mime: str,
    signer: Signer,
    *,
    generator: str = "시험용 생성 도구",
    source_type: str | None = AI_SOURCE,
    title: str | None = "시험 이미지",
    remote_url: str | None = None,
) -> bytes:
    """이미지에 매니페스트를 붙이고 서명해, 새 파일의 내용을 돌려준다.

    `remote_url`을 주면 매니페스트를 파일에 넣지 않고 "그 주소에 있다"는 표시만 남긴다.
    """
    action: dict = {"action": "c2pa.created"}
    if source_type:
        action["digitalSourceType"] = source_type
    manifest = {
        "claim_generator_info": [{"name": generator, "version": "1.0"}],
        "assertions": [{"label": "c2pa.actions", "data": {"actions": [action]}}],
    }
    if title:
        manifest["title"] = title

    info = c2pa.C2paSignerInfo(
        alg=b"es256", sign_cert=signer.chain_pem.encode(), private_key=signer.key_pem, ta_url=None
    )
    # 서명한 직후의 자체 검증은 끈다. 시험용 CA는 신뢰 목록에 없어서 검증이 "모르는 서명자"로 끝나기 때문이다.
    context = c2pa.Context.from_dict({"verify": {"verify_after_sign": False, "verify_trust": False}})
    out = io.BytesIO()
    with c2pa.Signer.from_info(info) as c2pa_signer, c2pa.Builder(json.dumps(manifest), context) as builder:
        if remote_url:
            builder.set_no_embed()
            builder.set_remote_url(remote_url)
        builder.sign(c2pa_signer, mime, io.BytesIO(data), out)
    return out.getvalue()
