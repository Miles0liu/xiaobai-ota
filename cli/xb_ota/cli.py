"""Command-line interface for xb-ota (Xiaobai Family iOS OTA)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import __version__
from .builder import archive_and_export_ipa, build_export_options
from .client import OTAServerClient
from .config import (
    DEFAULT_REQUIRED_UDIDS,
    VALID_AUDIENCES,
    VALID_CATEGORIES,
    VALID_CHANNELS,
    VALID_METHODS,
    AppConfig,
    RuntimeEnv,
    load_apps_registry,
    load_runtime_env,
    resolve_writable_apps_path,
    save_apps_registry,
    validate_build_number,
    validate_release_id,
    validate_slug,
)
from .errors import AuditError, ConfigError, ServerError, XBOTAError
from .ipa_audit import audit_ipa
from .keychain import (
    check_keychain,
    list_provisioning_profiles,
    list_signing_identities,
    verify_signing_preflight,
)
from .project import (
    compute_next_build_number,
    read_project_version_info,
    update_pbxproj_versions,
)


def _emit_json(data: Dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _detect_xcode_version() -> Dict[str, Optional[str]]:
    proc = subprocess.run(
        ["xcodebuild", "-version"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return {"available": None, "version": None, "build": None}
    lines = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
    version = lines[0] if len(lines) >= 1 else None
    build = lines[1] if len(lines) >= 2 else None
    return {"available": "yes", "version": version, "build": build}


def _extract_remote_max_build(remote_app: Dict[str, Any]) -> int:
    candidates: List[int] = [0]
    for key in ("max_build_number", "latest_build", "latest_build_number", "current_build"):
        val = remote_app.get(key)
        if isinstance(val, int):
            candidates.append(val)
        elif isinstance(val, str) and val.isdigit():
            candidates.append(int(val))
    cur = remote_app.get("current_release")
    if isinstance(cur, dict):
        bval = cur.get("build_number")
        if isinstance(bval, int):
            candidates.append(bval)
        elif isinstance(bval, str) and bval.isdigit():
            candidates.append(int(bval))
    return max(candidates)


def cmd_doctor(args: argparse.Namespace, env: RuntimeEnv) -> int:
    kc = check_keychain(env.keychain_path, unlock_password=env.keychain_password)
    identities = list_signing_identities(env.keychain_path)
    profiles = list_provisioning_profiles()
    xcode_info = _detect_xcode_version()

    apps_summary: List[Dict[str, Any]] = []
    registry_error: Optional[str] = None
    try:
        registry = load_apps_registry(env.apps_config_path)
        for slug, app in sorted(registry.apps.items()):
            matching_profiles = [
                p
                for p in profiles
                if not p.expired
                and app.team_id in p.team_ids
                and p.matches_bundle_id(app.bundle_id)
            ]
            # Sort exact bundle ID matches ahead of wildcard '*', then newest expiration date
            matching_profiles.sort(
                key=lambda p: (
                    0 if p.bundle_id_pattern == "*" else (1 if p.bundle_id_pattern.endswith(".*") else 2),
                    p.expiration_date or "",
                ),
                reverse=True,
            )
            best_profile = matching_profiles[0] if matching_profiles else None
            missing_udids: List[str] = []
            if best_profile and not best_profile.provisions_all_devices:
                dev_set = set(best_profile.provisioned_devices)
                missing_udids = [u for u in app.required_udids if u not in dev_set]
            elif best_profile is None:
                missing_udids = list(app.required_udids)

            apps_summary.append(
                {
                    "slug": slug,
                    "bundle_id": app.bundle_id,
                    "team_id": app.team_id,
                    "method": app.method,
                    "project_exists": Path(app.workspace or app.project or "").expanduser().exists(),
                    "matching_profile_count": len(matching_profiles),
                    "best_profile": (
                        {
                            "name": best_profile.name,
                            "uuid": best_profile.uuid,
                            "expiration_date": best_profile.expiration_date,
                            "days_remaining": best_profile.days_remaining,
                            "provisioned_device_count": len(best_profile.provisioned_devices),
                        }
                        if best_profile
                        else None
                    ),
                    "missing_udids": missing_udids,
                }
            )
    except XBOTAError as exc:
        registry_error = str(exc)

    server_probes: List[Dict[str, Any]] = []
    if not args.offline:
        client = OTAServerClient(env.server_urls, env.admin_token, timeout=4.0)
        server_probes = client.probe_all_endpoints()

    valid_identities = [i for i in identities if not i.expired]
    warnings: List[str] = []
    for ident in valid_identities:
        if ident.days_remaining is not None and ident.days_remaining < 30:
            warnings.append(
                f"Certificate '{ident.name}' expires in {ident.days_remaining} days ({ident.not_after})"
            )
    if not env.admin_token:
        warnings.append(f"OTA_ADMIN_TOKEN not configured (checked env and {env.env_file})")
    if not args.offline and server_probes and not any(p["reachable"] for p in server_probes):
        warnings.append("No configured OTA server endpoint is currently reachable")
    if registry_error:
        warnings.append(f"Apps config warning: {registry_error}")

    local_ready = bool(
        kc["exists"]
        and kc["accessible"]
        and len(valid_identities) > 0
        and xcode_info.get("available") == "yes"
    )
    server_reachable = any(p["reachable"] for p in server_probes) if not args.offline else None

    report: Dict[str, Any] = {
        "ok": local_ready,
        "cli_version": __version__,
        "xcode": xcode_info,
        "config": {
            "apps_config_path": str(env.apps_config_path),
            "apps_config_source": env.apps_config_source,
            "env_file_exists": env.env_file.is_file(),
            "admin_token_configured": bool(env.admin_token),
            "keychain_password_configured": bool(env.keychain_password),
        },
        "keychain": kc,
        "signing_identities": [i.to_dict() for i in identities],
        "valid_signing_identity_count": len(valid_identities),
        "provisioning_profile_count": len(profiles),
        "apps": apps_summary,
        "server": {
            "offline": bool(args.offline),
            "reachable": server_reachable,
            "endpoints": server_probes,
        },
        "warnings": warnings,
    }

    if args.json:
        _emit_json(report)
    else:
        print(f"xb-ota doctor (v{__version__}) — {'OK' if local_ready else 'NOT READY'}")
        print(f"  Xcode:     {xcode_info.get('version') or 'missing'} ({xcode_info.get('build') or '-'})")
        print(f"  Keychain:  {kc['path']} ({kc['info']})")
        print(f"  Certs:     {len(valid_identities)} valid / {len(identities)} total")
        for ident in identities:
            rem = f"{ident.days_remaining}d left" if ident.days_remaining is not None else "unknown expiry"
            print(f"    - {ident.name} [Team={ident.team_id or '?'}, {rem}, expires={ident.not_after or '?'}]")
        print(f"  Profiles:  {len(profiles)} found")
        print(f"  Config:    {env.apps_config_path} ({env.apps_config_source})")
        print(f"  AdminTok:  {'configured' if env.admin_token else 'not configured'}")
        if not args.offline:
            print("  Server:")
            for probe in server_probes:
                state = "OK" if probe["reachable"] else f"UNREACHABLE ({probe.get('error')})"
                print(f"    - {probe['url']}: {state}")
        if warnings:
            print("  Warnings:")
            for w in warnings:
                print(f"    ! {w}")

    return 0 if local_ready else 1


def cmd_apps_list(args: argparse.Namespace, env: RuntimeEnv) -> int:
    registry = load_apps_registry(env.apps_config_path)
    remote_by_slug: Dict[str, Dict[str, Any]] = {}
    remote_url: Optional[str] = None
    if args.remote:
        client = OTAServerClient(env.server_urls, env.admin_token)
        remote_url = client.resolve_active_url()
        for item in client.list_apps():
            if item.get("slug"):
                remote_by_slug[str(item["slug"])] = item

    rows: List[Dict[str, Any]] = []
    for slug, app in sorted(registry.apps.items()):
        entry = app.to_dict()
        entry["project_exists"] = Path(app.workspace or app.project or "").expanduser().exists()
        if args.remote:
            rem = remote_by_slug.get(slug)
            entry["remote_registered"] = rem is not None
            entry["remote_max_build"] = _extract_remote_max_build(rem) if rem else None
        rows.append(entry)

    result: Dict[str, Any] = {
        "ok": True,
        "config_path": str(env.apps_config_path),
        "config_source": env.apps_config_source,
        "remote_url": remote_url,
        "apps": rows,
    }
    if args.json:
        _emit_json(result)
    else:
        print(f"Configured apps ({env.apps_config_path}, source={env.apps_config_source}):")
        for row in rows:
            remote_tag = ""
            if args.remote:
                remote_tag = (
                    f" | remote_build={row['remote_max_build']}"
                    if row.get("remote_registered")
                    else " | remote=unregistered"
                )
            print(
                f"  - {row['slug']}: {row['display_name']} "
                f"[{row['bundle_id']} / Team={row['team_id']} / method={row['method']}]{remote_tag}"
            )
    return 0


def cmd_apps_register(args: argparse.Namespace, env: RuntimeEnv) -> int:
    target_path, registry = resolve_writable_apps_path(env)
    existing = registry.apps.get(args.slug)

    if existing and not args.allow_destructive_override:
        if existing.bundle_id != args.bundle_id or existing.team_id != args.team_id:
            raise ConfigError(
                f"Refusing to drift locked identity for existing app '{args.slug}': "
                f"existing=({existing.bundle_id}, {existing.team_id}) vs "
                f"requested=({args.bundle_id}, {args.team_id})",
                code="APP_IDENTITY_DRIFT",
                hint="Changing Bundle ID or Team ID breaks iOS sandbox save data. "
                "Pass --allow-destructive-override only if intentional.",
            )

    req_udids = list(args.required_udid) if args.required_udid else list(registry.default_required_udids or DEFAULT_REQUIRED_UDIDS)

    extra_build_settings: Dict[str, str] = {}
    for raw_pair in (args.build_setting or []):
        if "=" not in raw_pair:
            raise ConfigError(f"Invalid --build-setting '{raw_pair}': expected KEY=VALUE")
        k, v = raw_pair.split("=", 1)
        extra_build_settings[k.strip()] = v.strip()

    app = AppConfig(
        slug=args.slug,
        display_name=args.display_name,
        bundle_id=args.bundle_id,
        team_id=args.team_id,
        scheme=args.scheme,
        project=args.project,
        workspace=args.workspace,
        configuration=args.configuration,
        method=args.method,
        signing_style="automatic",
        embed_odr=not args.no_embed_odr,
        strip_swift_symbols=True,
        channel=args.channel,
        audience=args.audience,
        category=args.category,
        subtitle=args.subtitle,
        url_scheme=args.url_scheme,
        featured=True if args.featured else None,
        sync_project_version=not args.no_sync_project,
        override_product_bundle_id=not args.no_override_bundle_id,
        extra_build_settings=extra_build_settings,
        client_token_file=args.client_token_file,
        icon_source_path=args.icon_source_path,
        required_udids=req_udids,
    )
    app.validate()

    registry.apps[app.slug] = app
    save_apps_registry(registry, target_path)

    remote_result: Optional[Dict[str, Any]] = None
    client_token_saved_to: Optional[str] = None
    if args.sync_remote:
        client = OTAServerClient(env.server_urls, env.admin_token)
        payload: Dict[str, Any] = {
            "slug": app.slug,
            "display_name": app.display_name,
            "bundle_id": app.bundle_id,
            "team_id": app.team_id,
            "audience": app.audience,
        }
        if app.category is not None:
            payload["category"] = app.category
        if app.subtitle is not None:
            payload["subtitle"] = app.subtitle
        if app.url_scheme is not None:
            payload["url_scheme"] = app.url_scheme
        if app.featured is not None:
            payload["featured"] = app.featured
        if args.allow_destructive_override:
            payload["allow_destructive_override"] = True
        raw_remote = client.register_app(payload)

        # Never print or return raw client_token in stdout/logs; persist to 0600 file instead!
        token_val = raw_remote.pop("client_token", None)
        if token_val:
            token_file = (
                Path(app.client_token_file).expanduser()
                if app.client_token_file
                else (env.repo_root / ".local" / f"{app.slug}-client-token")
            )
            token_file.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(token_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(str(token_val).strip() + "\n")
            client_token_saved_to = str(token_file)
            if not app.client_token_file:
                app.client_token_file = str(token_file)
                registry.apps[app.slug] = app
                save_apps_registry(registry, target_path)

        remote_result = raw_remote

    out: Dict[str, Any] = {
        "ok": True,
        "saved_config_path": str(target_path),
        "app": app.to_dict(),
        "remote_synced": bool(args.sync_remote),
        "remote_response": remote_result,
        "client_token_saved_to": client_token_saved_to,
    }
    if args.json:
        _emit_json(out)
    else:
        print(f"Registered app '{app.slug}' ({app.bundle_id}, Team {app.team_id}) -> {target_path}")
        if args.sync_remote:
            print("  Synced to remote OTA server.")
        if client_token_saved_to:
            print(f"  Saved app-scoped client token (chmod 600) to {client_token_saved_to}")
    return 0


def cmd_verify_ipa(args: argparse.Namespace, env: RuntimeEnv) -> int:
    extract_dir = Path(args.extract_icons).expanduser().resolve() if args.extract_icons else None
    report = audit_ipa(
        Path(args.ipa_path),
        expected_bundle_id=args.expected_bundle_id,
        expected_team_id=args.expected_team_id,
        required_udids=list(args.require_udid or []),
        min_build=args.min_build,
        expected_method=args.expected_method,
        extract_icons_dir=extract_dir,
    )
    data = report.to_dict()
    if args.json:
        _emit_json(data)
    else:
        status = "PASS" if report.ok else "FAIL"
        print(f"IPA Audit [{status}]: {report.ipa_path}")
        print(f"  Bundle ID: {report.bundle_id} | Version: {report.version} (Build {report.raw_build_version})")
        print(f"  Team ID:   {report.team_id} | Identity: {report.signing_identity}")
        print(f"  SHA-256:   {report.ipa_sha256} ({report.ipa_size_bytes} bytes)")
        print(f"  Profile:   {report.profile_name} (expires {report.profile_expires_at}, {len(report.provisioned_devices)} devices)")
        for chk in report.checks:
            mark = "OK" if chk.passed else "FAIL"
            print(f"  [{mark}] {chk.name}: {chk.detail}")
        for w in report.warnings:
            print(f"  [WARN] {w}")
    return 0 if report.ok else 1


def cmd_rollback(args: argparse.Namespace, env: RuntimeEnv) -> int:
    safe_slug = validate_slug(args.slug)
    safe_build: Optional[int] = None
    safe_release_id: Optional[str] = None
    if args.to_build is not None:
        safe_build = validate_build_number(args.to_build)
    if args.to_release is not None:
        safe_release_id = validate_release_id(args.to_release)

    client = OTAServerClient(env.server_urls, env.admin_token)
    active_url = client.resolve_active_url()
    resp = client.rollback_app(
        safe_slug,
        build_number=safe_build,
        release_id=safe_release_id,
    )
    out = {
        "ok": True,
        "slug": safe_slug,
        "server_url": active_url,
        "requested_build": safe_build,
        "requested_release_id": safe_release_id,
        "server_response": resp,
    }
    if args.json:
        _emit_json(out)
    else:
        print(f"Rollback succeeded for '{safe_slug}' via {active_url}")
        print(json.dumps(resp, ensure_ascii=False, indent=2))
    return 0


def cmd_release(args: argparse.Namespace, env: RuntimeEnv) -> int:
    validate_slug(args.slug)
    registry = load_apps_registry(env.apps_config_path)
    app = registry.apps.get(args.slug)
    if app is None:
        raise ConfigError(
            f"Unknown app slug '{args.slug}' in {env.apps_config_path}",
            details={"available_slugs": sorted(registry.apps.keys())},
            hint="Register the app with `xb-ota apps register` or check .local/apps.json.",
        )

    method = args.method or app.method
    channel = args.channel or app.channel
    if method not in VALID_METHODS:
        raise ConfigError(f"Invalid --method '{method}': expected one of {VALID_METHODS}")
    if channel not in VALID_CHANNELS:
        raise ConfigError(f"Invalid --channel '{channel}': expected one of {VALID_CHANNELS}")

    # 1. Keychain & signing certificate preflight
    preflight = verify_signing_preflight(
        keychain_path=env.keychain_path,
        team_id=app.team_id,
        method=method,
        unlock_password=env.keychain_password,
    )

    # 2. Local project version info
    proj_info = read_project_version_info(app)
    target_version = args.version or proj_info.marketing_version

    # 3. Query server for locked identity & max build (mandatory for real publish, optional for dry-run/export-only)
    export_only_dir: Optional[Path] = (
        Path(args.export_only).expanduser().resolve() if args.export_only else None
    )
    require_server = not args.dry_run and export_only_dir is None

    server_max_build = 0
    server_url_used: Optional[str] = None
    remote_app: Optional[Dict[str, Any]] = None
    server_warnings: List[str] = []

    client = OTAServerClient(env.server_urls, env.admin_token)
    if require_server:
        server_url_used = client.resolve_active_url()
        remote_app = client.get_app(app.slug)
        if remote_app is None:
            raise ServerError(
                f"App '{app.slug}' is not registered on OTA server {server_url_used}",
                code="APP_NOT_REGISTERED_REMOTE",
                hint=f"Run `xb-ota apps register --slug {app.slug} ... --sync-remote` first.",
            )
    else:
        # Best-effort server query in dry-run/export-only when admin token exists
        if env.admin_token:
            try:
                server_url_used = client.resolve_active_url()
                remote_app = client.get_app(app.slug)
            except XBOTAError as exc:
                server_warnings.append(f"Offline/server check skipped: {exc}")

    if remote_app is not None:
        # Guard against Bundle ID / Team ID drift between local config and server registry
        rem_bid = remote_app.get("bundle_id")
        rem_tid = remote_app.get("team_id")
        if rem_bid and rem_bid != app.bundle_id:
            raise ConfigError(
                f"Bundle ID mismatch between local config ('{app.bundle_id}') and server ('{rem_bid}')",
                code="BUNDLE_ID_DRIFT",
            )
        if rem_tid and rem_tid != app.team_id:
            raise ConfigError(
                f"Team ID mismatch between local config ('{app.team_id}') and server ('{rem_tid}')",
                code="TEAM_ID_DRIFT",
            )
        server_max_build = _extract_remote_max_build(remote_app)

    # 4. Monotonic CFBundleVersion guard
    target_build = compute_next_build_number(
        local_build=proj_info.build_number,
        server_max_build=server_max_build,
        requested_build=args.build,
    )

    export_opts = build_export_options(
        method=method,
        team_id=app.team_id,
        signing_style=app.signing_style,
        embed_odr=app.embed_odr,
        strip_swift_symbols=app.strip_swift_symbols,
    )

    if args.dry_run:
        plan = {
            "ok": True,
            "dry_run": True,
            "slug": app.slug,
            "display_name": app.display_name,
            "bundle_id": app.bundle_id,
            "team_id": app.team_id,
            "channel": channel,
            "method": method,
            "local_version": proj_info.marketing_version,
            "local_build": proj_info.build_number,
            "server_url": server_url_used,
            "server_max_build": server_max_build,
            "target_version": target_version,
            "target_build": target_build,
            "git_commit": proj_info.git_commit,
            "notes": args.notes or "",
            "required_udids": app.required_udids,
            "export_options": export_opts,
            "preflight": preflight,
            "warnings": preflight.get("warnings", []) + server_warnings,
        }
        if args.json:
            _emit_json(plan)
        else:
            print(f"[DRY RUN] xb-ota release {app.slug}")
            print(f"  Bundle ID: {app.bundle_id} | Team ID: {app.team_id}")
            print(f"  Version:   {target_version} | Build: {target_build} (local={proj_info.build_number}, server={server_max_build})")
            print(f"  Method:    {method} | Channel: {channel} | Embed ODR: {app.embed_odr}")
            print(f"  Identity:  {preflight['selected_identity']['name']}")
            print(f"  UDIDs:     {len(app.required_udids)} required")
        return 0

    # 5. Prepare secret build settings (e.g. app-scoped OTAClientToken via 0600 xcconfig, never in argv/git)
    extra_secret_settings: Dict[str, str] = {}
    client_token = app.read_client_token()
    if client_token:
        extra_secret_settings["OTA_CLIENT_TOKEN"] = client_token

    # 6. Build & Export IPA
    log_dir = env.repo_root / ".local" / "logs"
    cleanup_dir: Optional[Path] = None
    if export_only_dir is not None:
        artifact_dir = export_only_dir
        artifact_dir.mkdir(parents=True, exist_ok=True)
    else:
        cleanup_dir = Path(tempfile.mkdtemp(prefix=f"xb-ota-release-{app.slug}-"))
        artifact_dir = cleanup_dir

    try:
        build_res = archive_and_export_ipa(
            app,
            build_number=target_build,
            marketing_version=target_version,
            method=method,
            output_dir=artifact_dir,
            log_dir=log_dir,
            extra_secret_settings=extra_secret_settings or None,
            keep_archive=bool(args.keep_archive),
        )

        # 7. Post-Build IPA Save-Safety Audit + Icon Extraction
        icons_dir = artifact_dir / "icons"
        fallback_icon = Path(app.icon_source_path).expanduser() if app.icon_source_path else None
        audit_report = audit_ipa(
            build_res.ipa_path,
            expected_bundle_id=app.bundle_id,
            expected_team_id=app.team_id,
            required_udids=app.required_udids,
            min_build=target_build,
            expected_method=method,
            extract_icons_dir=icons_dir,
            fallback_icon_path=fallback_icon,
        )

        if export_only_dir is not None:
            (artifact_dir / "audit-report.json").write_text(
                json.dumps(audit_report.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

        if not audit_report.ok:
            failed = [c.to_dict() for c in audit_report.checks if not c.passed]
            raise AuditError(
                f"Post-build IPA save-safety audit FAILED for '{app.slug}' ({len(failed)} failed checks); upload aborted",
                details={
                    "failed_checks": failed,
                    "audit": audit_report.to_dict(),
                },
                hint="Inspect failed checks (Bundle ID, Team ID, UDIDs, Profile expiry) before retrying.",
            )

        # 8. Export-only mode stops cleanly after audit
        if export_only_dir is not None:
            out_export: Dict[str, Any] = {
                "ok": True,
                "mode": "export_only",
                "slug": app.slug,
                "display_name": app.display_name,
                "bundle_id": audit_report.bundle_id,
                "team_id": audit_report.team_id,
                "version": audit_report.version,
                "build_number": audit_report.build_number,
                "channel": channel,
                "method": method,
                "git_commit": proj_info.git_commit,
                "ipa_path": str(build_res.ipa_path),
                "ipa_sha256": audit_report.ipa_sha256,
                "ipa_size_bytes": audit_report.ipa_size_bytes,
                "icons": audit_report.icons,
                "export_options_path": str(build_res.export_options_path),
                "timings": {
                    "archive_sec": build_res.archive_duration_sec,
                    "export_sec": build_res.export_duration_sec,
                },
                "audit": audit_report.to_dict(),
                "warnings": preflight.get("warnings", []) + audit_report.warnings + server_warnings,
            }
            if args.json:
                _emit_json(out_export)
            else:
                print(f"[EXPORT ONLY] Built & audited '{app.slug}' v{audit_report.version} (Build {audit_report.build_number})")
                print(f"  IPA:      {build_res.ipa_path} ({audit_report.ipa_size_bytes} bytes)")
                print(f"  SHA-256:  {audit_report.ipa_sha256}")
                print(f"  Identity: {audit_report.signing_identity} (Team {audit_report.team_id})")
                print(f"  Devices:  {len(audit_report.provisioned_devices)} provisioned, missing={audit_report.missing_udids}")
                print(f"  Icons:    57={audit_report.icons.get('icon_57')} | 512={audit_report.icons.get('icon_512')}")
            return 0

        # 9. Stream-upload to Unraid OTA Server /api/v1/admin/publish
        fields: Dict[str, str] = {
            "slug": app.slug,
            "version": audit_report.version,
            "build_number": str(audit_report.build_number),
            "channel": channel,
            "signing_method": method,
            "signing_identity": audit_report.signing_identity or "",
            "bundle_id": audit_report.bundle_id,
            "team_id": audit_report.team_id or app.team_id,
            "provisioned_devices_json": json.dumps(audit_report.provisioned_devices),
            "profile_expires_at": audit_report.profile_expires_at or "",
            "ipa_sha256": audit_report.ipa_sha256,
            "release_notes": args.notes or "",
            "git_commit": proj_info.git_commit,
        }
        upload_files: Dict[str, Path] = {"ipa": build_res.ipa_path}
        if audit_report.icons.get("icon_57"):
            upload_files["icon_57"] = Path(str(audit_report.icons["icon_57"]))
        if audit_report.icons.get("icon_512"):
            upload_files["icon_512"] = Path(str(audit_report.icons["icon_512"]))

        publish_resp = client.publish_release(fields=fields, files=upload_files)

        # Verify SHA-256 round-trip if echoed by server
        server_sha = publish_resp.get("ipa_sha256")
        if server_sha and server_sha != audit_report.ipa_sha256:
            raise ServerError(
                f"SHA-256 mismatch after publish: local={audit_report.ipa_sha256}, server={server_sha}",
                code="SHA256_MISMATCH",
            )

        # 10. Sync project.pbxproj ONLY after successful publish
        project_synced = False
        if app.project and app.sync_project_version and not args.no_sync_project:
            project_synced = update_pbxproj_versions(
                Path(app.project),
                build_number=target_build,
                marketing_version=target_version if args.version else None,
            )

        out_pub: Dict[str, Any] = {
            "ok": True,
            "mode": "publish",
            "slug": app.slug,
            "display_name": app.display_name,
            "bundle_id": audit_report.bundle_id,
            "team_id": audit_report.team_id,
            "version": audit_report.version,
            "build_number": audit_report.build_number,
            "channel": channel,
            "method": method,
            "git_commit": proj_info.git_commit,
            "ipa_sha256": audit_report.ipa_sha256,
            "ipa_size_bytes": audit_report.ipa_size_bytes,
            "server_url": server_url_used,
            "project_version_synced": project_synced,
            "timings": {
                "archive_sec": build_res.archive_duration_sec,
                "export_sec": build_res.export_duration_sec,
            },
            "audit_summary": {
                "ok": audit_report.ok,
                "signing_identity": audit_report.signing_identity,
                "profile_name": audit_report.profile_name,
                "profile_expires_at": audit_report.profile_expires_at,
                "provisioned_device_count": len(audit_report.provisioned_devices),
                "checks_passed": sum(1 for c in audit_report.checks if c.passed),
                "checks_total": len(audit_report.checks),
            },
            "release": publish_resp,
            "warnings": preflight.get("warnings", []) + audit_report.warnings,
        }

        if args.json:
            _emit_json(out_pub)
        else:
            print(f"Published '{app.slug}' v{audit_report.version} (Build {audit_report.build_number}) -> {server_url_used}")
            print(f"  Release ID: {publish_resp.get('release_id', '-')}")
            print(f"  SHA-256:    {audit_report.ipa_sha256} ({audit_report.ipa_size_bytes} bytes)")
            if publish_resp.get("portal_url"):
                print(f"  Portal:     {publish_resp['portal_url']}")
            if publish_resp.get("install_url_public"):
                print(f"  Install:    {publish_resp['install_url_public']}")
        return 0
    finally:
        if cleanup_dir is not None:
            shutil.rmtree(cleanup_dir, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xb-ota",
        description="Xiaobai Family iOS OTA — headless build, sign, save-safety audit, and publish CLI.",
    )
    parser.add_argument("--version", action="version", version=f"xb-ota {__version__}")

    subparsers = parser.add_subparsers(dest="command", required=True)

    # Common parent parser for config/env/json flags
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="Path to apps.json (default: .local/apps.json)")
    common.add_argument("--env-file", help="Path to ota.env (default: .local/ota.env)")
    common.add_argument("--server-url", help="Override OTA server URL")
    common.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # doctor
    p_doc = subparsers.add_parser("doctor", parents=[common], help="Check Keychain, certs, profiles, and Unraid server")
    p_doc.add_argument("--offline", action="store_true", help="Skip remote Unraid server connectivity check")
    p_doc.set_defaults(handler=cmd_doctor)

    # apps
    p_apps = subparsers.add_parser("apps", help="Manage local and remote OTA app registrations")
    apps_sub = p_apps.add_subparsers(dest="apps_command", required=True)

    p_apps_list = apps_sub.add_parser("list", parents=[common], help="List registered apps")
    p_apps_list.add_argument("--remote", action="store_true", help="Also query Unraid OTA server")
    p_apps_list.set_defaults(handler=cmd_apps_list)

    p_apps_reg = apps_sub.add_parser("register", parents=[common], help="Register or update an app in apps.json (and optionally remote)")
    p_apps_reg.add_argument("--slug", required=True, help="App slug (e.g. canary, mygame)")
    p_apps_reg.add_argument("--display-name", required=True, help="Human-friendly display name")
    p_apps_reg.add_argument("--bundle-id", required=True, help="Locked CFBundleIdentifier")
    p_apps_reg.add_argument("--team-id", default="TEAMID1234", help="Locked 10-char Apple Team ID")
    proj_grp = p_apps_reg.add_mutually_exclusive_group(required=True)
    proj_grp.add_argument("--project", help="Path to .xcodeproj")
    proj_grp.add_argument("--workspace", help="Path to .xcworkspace")
    p_apps_reg.add_argument("--scheme", required=True, help="Xcode scheme name")
    p_apps_reg.add_argument("--configuration", default="Release", help="Build configuration (default: Release)")
    p_apps_reg.add_argument("--audience", choices=VALID_AUDIENCES, default="family")
    p_apps_reg.add_argument("--category", choices=VALID_CATEGORIES, help="Store category (game/media/productivity/utility/life/other)")
    p_apps_reg.add_argument("--subtitle", help="Concise store subtitle (max 160 chars)")
    p_apps_reg.add_argument("--url-scheme", help="Optional custom URL scheme for 'Open App' button")
    p_apps_reg.add_argument("--featured", action="store_true", help="Mark as featured spotlight app in store")
    p_apps_reg.add_argument("--method", choices=VALID_METHODS, default="debugging")
    p_apps_reg.add_argument("--channel", choices=VALID_CHANNELS, default="stable")
    p_apps_reg.add_argument("--required-udid", action="append", default=[], help="Required iOS device UDID (repeatable)")
    p_apps_reg.add_argument("--client-token-file", help="Path to local 0600 file storing app read-only token")
    p_apps_reg.add_argument("--icon-source-path", help="Optional fallback 1024px PNG icon path")
    p_apps_reg.add_argument("--no-embed-odr", action="store_true", help="Disable embedOnDemandResourcesAssetPacksInBundle")
    p_apps_reg.add_argument("--no-sync-project", action="store_true", help="Do not update project.pbxproj after release")
    p_apps_reg.add_argument("--no-override-bundle-id", action="store_true", help="Do not pass PRODUCT_BUNDLE_IDENTIFIER globally to xcodebuild archive (required for apps with extensions)")
    p_apps_reg.add_argument("--build-setting", action="append", default=[], metavar="KEY=VALUE", help="Extra xcodebuild archive build setting (repeatable)")
    p_apps_reg.add_argument("--sync-remote", action="store_true", help="Also register/sync app with Unraid OTA server")
    p_apps_reg.add_argument("--allow-destructive-override", action="store_true", help="Allow changing locked bundle_id/team_id (DANGEROUS)")
    p_apps_reg.set_defaults(handler=cmd_apps_register)

    # release
    p_rel = subparsers.add_parser("release", parents=[common], help="Build, sign, save-safety audit, and publish an iOS app")
    p_rel.add_argument("slug", help="App slug from apps.json")
    p_rel.add_argument("--notes", default="", help="Release notes shown to family/owner")
    p_rel.add_argument("--version", dest="version", help="Override MARKETING_VERSION (X.Y.Z)")
    p_rel.add_argument("--build", type=int, help="Explicit monotonic CFBundleVersion (default: max(local, server) + 1)")
    p_rel.add_argument("--channel", choices=VALID_CHANNELS, help="Release channel (default: app config)")
    p_rel.add_argument("--method", choices=VALID_METHODS, help="Export signing method: debugging or release-testing")
    p_rel.add_argument("--dry-run", action="store_true", help="Run preflight & version calculation without building or uploading")
    p_rel.add_argument("--export-only", metavar="DIR", help="Build, export, and audit IPA into DIR without uploading")
    p_rel.add_argument("--no-sync-project", action="store_true", help="Do not update CURRENT_PROJECT_VERSION in project.pbxproj")
    p_rel.add_argument("--keep-archive", action="store_true", help="Keep .xcarchive alongside exported IPA (with --export-only)")
    p_rel.set_defaults(handler=cmd_release)

    # rollback
    p_rb = subparsers.add_parser("rollback", parents=[common], help="Atomically roll back active release pointer on server")
    p_rb.add_argument("slug", help="App slug")
    rb_grp = p_rb.add_mutually_exclusive_group(required=True)
    rb_grp.add_argument("--to-build", type=int, help="Target historical build number")
    rb_grp.add_argument("--to-release", help="Target historical release_id")
    p_rb.set_defaults(handler=cmd_rollback)

    # verify-ipa
    p_ver = subparsers.add_parser("verify-ipa", parents=[common], help="Offline Save-Safety Auditor for any .ipa file")
    p_ver.add_argument("ipa_path", help="Path to .ipa file")
    p_ver.add_argument("--expected-bundle-id", required=True, help="Required exact CFBundleIdentifier")
    p_ver.add_argument("--expected-team-id", required=True, help="Required exact 10-char Apple Team ID")
    p_ver.add_argument("--require-udid", action="append", default=[], help="Required device UDID in ProvisionedDevices (repeatable)")
    p_ver.add_argument("--min-build", type=int, help="Minimum required integer CFBundleVersion")
    p_ver.add_argument("--expected-method", choices=VALID_METHODS, help="Verify signing method consistency")
    p_ver.add_argument("--extract-icons", metavar="DIR", help="Extract 57px and 512px PNG icons into DIR")
    p_ver.set_defaults(handler=cmd_verify_ipa)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    want_json = bool(getattr(args, "json", False))

    try:
        env = load_runtime_env(
            config_path=getattr(args, "config", None),
            env_file=getattr(args, "env_file", None),
            server_url=getattr(args, "server_url", None),
        )
        return int(args.handler(args, env))
    except XBOTAError as exc:
        if want_json:
            _emit_json(exc.to_dict())
        else:
            print(f"ERROR [{exc.code}]: {exc}", file=sys.stderr)
            if exc.hint:
                print(f"Hint: {exc.hint}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if want_json:
            _emit_json({"ok": False, "error": {"code": "INTERRUPTED", "message": "Interrupted by user"}})
        else:
            print("Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        err = XBOTAError(f"Unexpected error: {exc}", code="UNEXPECTED_ERROR")
        if want_json:
            _emit_json(err.to_dict())
        else:
            print(f"ERROR [UNEXPECTED_ERROR]: {exc}", file=sys.stderr)
        return 1
