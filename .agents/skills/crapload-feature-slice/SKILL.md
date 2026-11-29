---
name: crapload-feature-slice
description: Use this skill when adding models, database migrations, schemas, services, ResourceView/ActionView endpoints, or vertical-slice features inside a Crapload application.
---

# Crapload Feature Slice Workflow

1. **Scaffold cleanly**:
   - `uv run crapload startapp <slice>` or `uv run crapload scaffold <resource> <field:type ...> [--soft-delete]`
   - Keeps slices isolated under `server/apps/<slice>/` (`models.py`, `schemas.py`, `services.py`, `views.py`, `routes.py`, `admin.py`).
2. **Thin Views & `services.py` Boundary**:
   - Put multi-model writes, transactions, billing/job side-effects, and domain rules in `services.py` functions accepting explicit `db`.
   - Keep `views.py` focused on `permission_classes` (default `IsAuthenticated`, explicit `AllowAny` only when public), `throttle_classes`, schema validation, and response serialization.
3. **Cross-Slice Imports**:
   - Slices may only cross-import another slice's `services`, `schemas`, or `__init__`. Never import another slice's private `views`, `routes`, `admin`, or `models`.
4. **ORM & Migrations**:
   - Models inherit `BaseModel` (auto ULID `id`, `created_at`, `updated_at`), `SoftDeleteModel`, or `VersionedModel`.
   - Always use parameterized `QuerySet` chains; never interpolate SQL values.
   - Generate reversible SQL migrations: `uv run crapload migrations && uv run crapload migrate`.
5. **Typed `@backend` Codegen & Verification**:
   - Run `uv run crapload generate`, `uv run crapload routes --json`, `uv run crapload doctor --json`, and `uv run pytest -q`.
