#!/usr/bin/env python3
"""
DEPLOYMENT COMPATIBILITY GATE (BUG-077 / BUG-078 FORWARD-ONLY POLICY)
====================================================================
Enforces forward-only release policy for Authentication & JWT Revocation.
Prevents deployment or rollback to any legacy codebase that lacks token_version
enforcement in token issuance, validation, and database schema.

Exit Codes:
  0: COMPATIBLE - Target release meets minimum security baseline.
  1: REJECTED   - Target release lacks token_version safety; rollback blocked.
"""

import sys
import os
import ast
import argparse
from pathlib import Path


def check_security_module(security_path: Path) -> tuple[bool, str]:
    if not security_path.exists():
        return False, f"Missing security module: {security_path}"
    
    content = security_path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(content)
    except SyntaxError as e:
        return False, f"Syntax error in security module: {e}"

    # Verify create_access_token has token_version without default
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "create_access_token":
            arg_names = [a.arg for a in node.args.args]
            if "token_version" not in arg_names:
                return False, "create_access_token lacks 'token_version' parameter"
            
            # Check defaults: positional args defaults are aligned to end of args
            # num_defaults = len(node.args.defaults)
            # args_with_defaults = arg_names[len(arg_names) - num_defaults:]
            defaults_offset = len(node.args.args) - len(node.args.defaults)
            tv_index = arg_names.index("token_version")
            if tv_index >= defaults_offset:
                return False, "create_access_token must NOT provide a default value for 'token_version'"
            
            # Check that "tv" is in the encoded payload dict
            if '"tv"' not in content and "'tv'" not in content:
                return False, "create_access_token does not encode 'tv' claim in JWT payload"
            return True, "create_access_token enforces token_version correctly"

    return False, "Function 'create_access_token' not found in security module"


def check_permissions_module(permissions_path: Path) -> tuple[bool, str]:
    if not permissions_path.exists():
        return False, f"Missing permissions module: {permissions_path}"
    
    content = permissions_path.read_text(encoding="utf-8")
    if "tv" not in content:
        return False, "permissions module does not reference 'tv' claim"
    if "token_version" not in content:
        return False, "permissions module does not check against user.token_version"
    
    # Check rejection when tv != user.token_version
    if "tv_val != user_tv" not in content and "tv != user.token_version" not in content and "tv_val != user" not in content:
        return False, "permissions module does not reject tokens with mismatched token_version"
    
    return True, "get_current_user_payload enforces token_version validation"


def check_accounts_service(accounts_path: Path) -> tuple[bool, str]:
    if not accounts_path.exists():
        return False, f"Missing accounts service module: {accounts_path}"
    
    content = accounts_path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(content)
        has_increment = any(
            isinstance(node, ast.FunctionDef) and node.name == "increment_token_version"
            for node in ast.walk(tree)
        )
        if not has_increment:
            return False, "accounts service lacks 'increment_token_version' method"
    except SyntaxError:
        if "def increment_token_version" not in content:
            return False, "accounts service lacks 'increment_token_version' method"
    
    return True, "accounts service provides increment_token_version"


def check_migration_file(alembic_versions_path: Path) -> tuple[bool, str]:
    if not alembic_versions_path.exists():
        return False, f"Missing Alembic versions directory: {alembic_versions_path}"
    
    # Check for migration adding token_version
    migration_found = False
    for migration_file in alembic_versions_path.glob("*.py"):
        text = migration_file.read_text(encoding="utf-8")
        if "token_version" in text and "add_column" in text:
            migration_found = True
            break
            
    if not migration_found:
        return False, "No Alembic migration found adding 'token_version' to user table"
    
    return True, "Alembic migration for token_version verified"


def verify_release(target_dir: Path) -> tuple[bool, list[str]]:
    reasons = []
    
    sec_path = target_dir / "backend" / "app" / "core" / "security.py"
    perm_path = target_dir / "backend" / "app" / "core" / "permissions.py"
    acc_path = target_dir / "backend" / "app" / "modules" / "accounts" / "service.py"
    mig_path = target_dir / "backend" / "alembic" / "versions"
    
    # Fallback to root relative if running from inside backend/
    if not sec_path.exists() and (target_dir / "app" / "core" / "security.py").exists():
        sec_path = target_dir / "app" / "core" / "security.py"
        perm_path = target_dir / "app" / "core" / "permissions.py"
        acc_path = target_dir / "app" / "modules" / "accounts" / "service.py"
        mig_path = target_dir / "alembic" / "versions"
    
    checks = [
        ("Security Module", check_security_module(sec_path)),
        ("Permissions Module", check_permissions_module(perm_path)),
        ("Accounts Service", check_accounts_service(acc_path)),
        ("Database Migration", check_migration_file(mig_path)),
    ]
    
    all_passed = True
    for name, (passed, msg) in checks:
        if not passed:
            all_passed = False
            reasons.append(f"FAILED [{name}]: {msg}")
        else:
            reasons.append(f"PASSED [{name}]: {msg}")
            
    return all_passed, reasons


def main():
    parser = argparse.ArgumentParser(description="Forward-only deployment safety verification (BUG-077 / BUG-078)")
    parser.add_argument("--target-dir", type=str, default=".", help="Root directory of target release to verify")
    args = parser.parse_args()
    
    target_path = Path(args.target_dir).resolve()
    print(f"============================================================")
    print(f"DEPLOYMENT COMPATIBILITY GATE: Verifying {target_path}")
    print(f"============================================================")
    
    passed, results = verify_release(target_path)
    for res in results:
        print(f"  {res}")
        
    print(f"============================================================")
    if passed:
        print("[DEPLOYMENT GATE PASSED] Target release satisfies forward-only policy.")
        print("token_version enforcement and revocation safety verified.")
        sys.exit(0)
    else:
        print("[DEPLOYMENT GATE BLOCKED] Target release violates forward-only policy.")
        print("REASON: Rollback to this release would re-enable revoked JWT tokens (BUG-077).")
        print("ACTION: Deployment/Rollback aborted.")
        sys.exit(1)


if __name__ == "__main__":
    main()
