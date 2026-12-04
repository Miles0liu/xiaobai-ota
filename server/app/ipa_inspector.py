"""Server-side IPA binary inspector (zipfile + plistlib + ASN.1/CMS SignedData parser)."""

from __future__ import annotations

import datetime
import fnmatch
import plistlib
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

OID_SIGNED_DATA = "1.2.840.113549.1.7.2"
OID_DATA = "1.2.840.113549.1.7.1"


class IPAInspectionError(ValueError):
    """Raised when an IPA or its embedded provisioning profile is invalid."""


@dataclass(frozen=True)
class IPAInspectionResult:
    app_bundle_name: str
    bundle_id: str
    team_id: str
    version: str
    build_number: int
    provisioned_devices: list[str]
    profile_expires_at: str
    profile_name: str
    get_task_allow: bool | None
    app_identifier_entitlement: str


@dataclass(frozen=True)
class _Asn1Node:
    tag: int
    constructed: bool
    value: bytes
    children: list["_Asn1Node"]
    end_offset: int


def _decode_oid(raw: bytes) -> str:
    if not raw:
        raise IPAInspectionError("Empty ASN.1 OID")
    first = raw[0]
    arcs = [first // 40, first % 40]
    val = 0
    in_progress = False
    for b in raw[1:]:
        val = (val << 7) | (b & 0x7F)
        in_progress = True
        if not (b & 0x80):
            arcs.append(val)
            val = 0
            in_progress = False
    if in_progress:
        raise IPAInspectionError("Truncated ASN.1 OID")
    return ".".join(str(x) for x in arcs)


def _read_tlv(data: bytes, offset: int, limit: int | None = None, depth: int = 0) -> _Asn1Node:
    if depth > 32:
        raise IPAInspectionError("ASN.1 nesting depth exceeded")
    end_limit = len(data) if limit is None else limit
    if offset >= end_limit:
        raise IPAInspectionError("Unexpected end of ASN.1 data")

    tag = data[offset]
    constructed = bool(tag & 0x20)
    pos = offset + 1
    if (tag & 0x1F) == 0x1F:
        # High-tag-number form
        while True:
            if pos >= end_limit:
                raise IPAInspectionError("Truncated high-form ASN.1 tag")
            b = data[pos]
            pos += 1
            if not (b & 0x80):
                break

    if pos >= end_limit:
        raise IPAInspectionError("Truncated ASN.1 length")
    length_byte = data[pos]
    pos += 1

    if length_byte == 0x80:
        # Indefinite length (valid only for constructed BER types)
        if not constructed:
            raise IPAInspectionError("Indefinite length on primitive ASN.1 type")
        val_start = pos
        children: list[_Asn1Node] = []
        while True:
            if pos + 2 > end_limit:
                raise IPAInspectionError("Missing EOC marker in indefinite-length ASN.1")
            if data[pos] == 0x00 and data[pos + 1] == 0x00:
                val_end = pos
                pos += 2
                break
            child = _read_tlv(data, pos, end_limit, depth + 1)
            children.append(child)
            pos = child.end_offset
        return _Asn1Node(
            tag=tag,
            constructed=True,
            value=data[val_start:val_end],
            children=children,
            end_offset=pos,
        )

    if length_byte < 0x80:
        length = length_byte
    else:
        num_octets = length_byte & 0x7F
        if num_octets == 0 or num_octets > 4 or pos + num_octets > end_limit:
            raise IPAInspectionError("Invalid ASN.1 length encoding")
        length = int.from_bytes(data[pos : pos + num_octets], "big")
        pos += num_octets

    val_end = pos + length
    if val_end > end_limit:
        raise IPAInspectionError("ASN.1 element extends past buffer")

    val_bytes = data[pos:val_end]
    children = []
    if constructed:
        cpos = pos
        while cpos < val_end:
            child = _read_tlv(data, cpos, val_end, depth + 1)
            children.append(child)
            cpos = child.end_offset

    return _Asn1Node(
        tag=tag,
        constructed=constructed,
        value=val_bytes,
        children=children,
        end_offset=val_end,
    )


def _collect_octet_string(node: _Asn1Node) -> bytes:
    if node.tag == 0x04 and not node.constructed:
        return node.value
    if node.tag == 0x24 and node.constructed:
        parts: list[bytes] = []
        for child in node.children:
            parts.append(_collect_octet_string(child))
        return b"".join(parts)
    raise IPAInspectionError(f"Expected OCTET STRING (0x04/0x24), got tag 0x{node.tag:02x}")


def extract_cms_plist_bytes(cms_der: bytes) -> bytes:
    """Parse DER/BER CMS ContentInfo(SignedData) and return encapsulated eContent bytes."""
    if not cms_der:
        raise IPAInspectionError("Empty embedded.mobileprovision")

    root = _read_tlv(cms_der, 0)
    if root.tag != 0x30 or len(root.children) < 2:
        raise IPAInspectionError("Invalid CMS ContentInfo SEQUENCE")

    content_type_node = root.children[0]
    if content_type_node.tag != 0x06:
        raise IPAInspectionError("Missing CMS contentType OID")
    if _decode_oid(content_type_node.value) != OID_SIGNED_DATA:
        raise IPAInspectionError("embedded.mobileprovision is not CMS SignedData")

    wrapper = root.children[1]
    if wrapper.tag != 0xA0 or not wrapper.children:
        raise IPAInspectionError("Missing CMS SignedData [0] explicit wrapper")

    signed_data = wrapper.children[0]
    if signed_data.tag != 0x30 or len(signed_data.children) < 3:
        raise IPAInspectionError("Invalid CMS SignedData SEQUENCE")

    # SignedData: version (0), digestAlgorithms (1), encapContentInfo (2)
    encap = signed_data.children[2]
    if encap.tag != 0x30 or len(encap.children) < 2:
        raise IPAInspectionError("Invalid CMS encapContentInfo SEQUENCE")

    econtent_type = encap.children[0]
    if econtent_type.tag != 0x06 or _decode_oid(econtent_type.value) != OID_DATA:
        raise IPAInspectionError("Unexpected CMS eContentType OID")

    econtent_wrapper = encap.children[1]
    if econtent_wrapper.tag != 0xA0 or not econtent_wrapper.children:
        raise IPAInspectionError("Missing CMS eContent [0] wrapper")

    # Concatenate octet string chunks (supports definite/indefinite primitive & constructed)
    if len(econtent_wrapper.children) == 1:
        return _collect_octet_string(econtent_wrapper.children[0])
    return b"".join(_collect_octet_string(c) for c in econtent_wrapper.children)


def parse_mobileprovision(cms_bytes: bytes) -> dict[str, Any]:
    plist_bytes = extract_cms_plist_bytes(cms_bytes)
    try:
        parsed = plistlib.loads(plist_bytes)
    except Exception as exc:
        raise IPAInspectionError(f"Failed to parse mobileprovision plist: {exc}") from exc
    if not isinstance(parsed, dict):
        raise IPAInspectionError("mobileprovision plist root is not a dictionary")
    return parsed


def _format_utc_iso(dt: Any) -> str:
    if isinstance(dt, datetime.datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        else:
            dt = dt.astimezone(datetime.timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(dt, str) and dt.strip():
        return dt.strip()
    raise IPAInspectionError("Missing or invalid ExpirationDate in embedded.mobileprovision")


def _app_id_matches(entitlement_app_id: str, team_id: str, bundle_id: str) -> bool:
    expected = f"{team_id}.{bundle_id}"
    if entitlement_app_id == expected:
        return True
    # Wildcard provisioning profile: e.g. TEAMID1234.* or TEAMID1234.com.example.*
    if "*" in entitlement_app_id and entitlement_app_id.startswith(f"{team_id}."):
        return fnmatch.fnmatchcase(expected, entitlement_app_id)
    return False


def inspect_ipa(ipa_path: Path) -> IPAInspectionResult:
    """Independently inspect an .ipa archive's Info.plist and embedded.mobileprovision."""
    if not zipfile.is_zipfile(ipa_path):
        raise IPAInspectionError("Uploaded IPA is not a valid zip archive")

    try:
        zf = zipfile.ZipFile(ipa_path, "r")
    except zipfile.BadZipFile as exc:
        raise IPAInspectionError(f"Corrupt IPA archive: {exc}") from exc

    with zf:
        app_dirs: set[str] = set()
        for name in zf.namelist():
            if name.startswith("/") or ".." in Path(name).parts:
                raise IPAInspectionError(f"Unsafe archive member path: {name}")
            parts = name.split("/")
            if len(parts) >= 3 and parts[0] == "Payload" and parts[1].endswith(".app"):
                app_dirs.add(parts[1])

        if len(app_dirs) != 1:
            raise IPAInspectionError(
                f"Expected exactly 1 .app bundle under Payload/, found {len(app_dirs)}"
            )

        app_dir = next(iter(app_dirs))
        info_plist_member = f"Payload/{app_dir}/Info.plist"
        profile_member = f"Payload/{app_dir}/embedded.mobileprovision"

        try:
            info_bytes = zf.read(info_plist_member)
        except KeyError as exc:
            raise IPAInspectionError(f"Missing {info_plist_member} in IPA") from exc

        try:
            info_plist = plistlib.loads(info_bytes)
        except Exception as exc:
            raise IPAInspectionError(f"Invalid Info.plist: {exc}") from exc

        if not isinstance(info_plist, dict):
            raise IPAInspectionError("Info.plist root is not a dictionary")

        bundle_id = str(info_plist.get("CFBundleIdentifier", "")).strip()
        if not bundle_id:
            raise IPAInspectionError("Missing CFBundleIdentifier in Info.plist")

        raw_build = str(info_plist.get("CFBundleVersion", "")).strip()
        if not raw_build:
            raise IPAInspectionError("Missing CFBundleVersion in Info.plist")
        try:
            build_number = int(raw_build)
        except ValueError as exc:
            raise IPAInspectionError(
                f"CFBundleVersion must be an integer build number, got {raw_build!r}"
            ) from exc
        if build_number <= 0:
            raise IPAInspectionError("CFBundleVersion must be a positive integer")

        version = str(info_plist.get("CFBundleShortVersionString", "")).strip()
        if not version:
            raise IPAInspectionError("Missing CFBundleShortVersionString in Info.plist")

        try:
            profile_bytes = zf.read(profile_member)
        except KeyError as exc:
            raise IPAInspectionError(
                f"Missing {profile_member}; unsigned or simulator IPA rejected"
            ) from exc

        profile = parse_mobileprovision(profile_bytes)

        team_ids = profile.get("TeamIdentifier")
        if not isinstance(team_ids, list) or not team_ids or not str(team_ids[0]).strip():
            raise IPAInspectionError("Missing TeamIdentifier in embedded.mobileprovision")
        team_id = str(team_ids[0]).strip()

        entitlements = profile.get("Entitlements")
        if not isinstance(entitlements, dict):
            raise IPAInspectionError("Missing Entitlements in embedded.mobileprovision")

        ent_team = str(entitlements.get("com.apple.developer.team-identifier", "")).strip()
        if ent_team and ent_team != team_id:
            raise IPAInspectionError(
                f"TeamIdentifier mismatch between profile ({team_id}) and entitlements ({ent_team})"
            )

        app_id_ent = str(entitlements.get("application-identifier", "")).strip()
        if not app_id_ent:
            raise IPAInspectionError("Missing application-identifier entitlement in mobileprovision")
        if not _app_id_matches(app_id_ent, team_id, bundle_id):
            raise IPAInspectionError(
                f"Provisioning profile application-identifier ({app_id_ent}) does not permit {team_id}.{bundle_id}"
            )

        raw_devices = profile.get("ProvisionedDevices", [])
        if raw_devices is None:
            raw_devices = []
        if not isinstance(raw_devices, list):
            raise IPAInspectionError("Invalid ProvisionedDevices field in mobileprovision")
        devices = sorted({str(d).strip() for d in raw_devices if str(d).strip()})

        expires_at = _format_utc_iso(profile.get("ExpirationDate"))
        profile_name = str(profile.get("Name", "")).strip()
        get_task_allow = entitlements.get("get-task-allow")
        if get_task_allow is not None:
            get_task_allow = bool(get_task_allow)

        return IPAInspectionResult(
            app_bundle_name=app_dir,
            bundle_id=bundle_id,
            team_id=team_id,
            version=version,
            build_number=build_number,
            provisioned_devices=devices,
            profile_expires_at=expires_at,
            profile_name=profile_name,
            get_task_allow=get_task_allow,
            app_identifier_entitlement=app_id_ent,
        )
