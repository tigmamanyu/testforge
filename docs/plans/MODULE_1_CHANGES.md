Goal
Let any value in .env be referenced from YAML as {{NAME}}, with the real value used only at typing/assertion time and redacted everywhere else — without touching the runner each time a new secret is added.
The cleanest convention is:
# .env
SECRET_ADMIN_PASSWORD=...
SECRET_REGISTRATION_PIN=...
# spec.yaml
test_data:
  admin_password: "{{ADMIN_PASSWORD}}"
  pin: "{{REGISTRATION_PIN}}"
SECRET_<NAME> in .env → {{NAME}} in YAML. Existing TEST_USERNAME, TEST_PASSWORD, and GOOGLE_API_KEY keep working.
1. Settings changes (config.py)
Add a named-secrets field
extra_secrets: dict[str, SecretStr] = Field(default_factory=dict)
Using SecretStr keeps values out of repr() and model_dump_json().
Parse SECRET_* keys in Settings.from_env
The existing _ENV_TO_FIELD map is explicit, so it will not pick up new keys. Add a scan of the merged environment:
- Prefix: SECRET_
- Suffix becomes the placeholder name: SECRET_ADMIN_PASSWORD → ADMIN_PASSWORD
- Normalise to uppercase, validate with ^[A-Z][A-Z0-9_]*$
- Skip empty values (SECRET_FOO= means unset)
- Reject invalid names with a ConfigError that names the env key, not the value
- Reject collisions with built-ins (SECRET_TEST_PASSWORD, SECRET_GOOGLE_API_KEY)
- Reject two env keys that normalise to the same name
Sketch:
SECRET_ENV_PREFIX = "SECRET_"
_SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")

# inside Settings.from_env
extra: dict[str, str] = {}
for key, value in merged.items():
    if not key.startswith(SECRET_ENV_PREFIX):
        continue
    name = key[len(SECRET_ENV_PREFIX):].upper()
    if not _SECRET_NAME.fullmatch(name):
        raise ConfigError(f"{key}: invalid secret name; use SECRET_<UPPER_NAME>")
    if not value.strip():
        continue
    if name in BUILTIN_SECRET_NAMES:
        raise ConfigError(f"{key} conflicts with the built-in {name}")
    if name in extra:
        raise ConfigError(f"{key}: duplicate secret name {name}")
    extra[name] = value

if extra:
    data["extra_secrets"] = extra
No other config keys need to change.
2. Redactor changes (safety/redact.py)
Register the extra secrets
Extend SecretRedactor.from_settings:
for name, value in settings.extra_secrets.items():
    secrets["{{" + name + "}}"] = value
Then everything that already uses the redactor works automatically:
- BrowserTools.fill / select / navigate substitute {{NAME}} before acting.
- redact() masks the real value in prompts, observations, step logs, traces, JSON/JUnit reports, and console output.
- format_test_data keeps showing the placeholder, not the value.
Add a helper for validation
@property
def placeholder_names(self) -> tuple[str, ...]:
    return tuple(sorted(name[2:-2] for name in self._secrets))
This lets the spec loader and CLI know which placeholders are valid.
No changes to the substitution/redaction algorithm itself.
3. Assertion substitution (browser/assertions.py)
This is the one non-obvious gap. PageObserver redacts secrets in the page text, so the agent sees {{ADMIN_PASSWORD}} instead of the real value. If the agent then calls:
assert_text(selector="#status", expected="{{ADMIN_PASSWORD}}")
the assertion currently compares the literal placeholder against the real page text and fails.
Add substitution for assertion expected values:
- assert_url: substitute expected before _validate_mode and matching.
- assert_text: same.
- assert_visible / assert_not_visible: leave selectors alone.
- assert_count: no string expected.
Sketch:
def _substitute(self, text: str) -> str:
    return self.redactor.substitute(text) if self.redactor is not None else text

def assert_text(self, selector, expected, *, mode="contains", timeout_ms=None):
    expected = self._substitute(expected)
    ...
Evidence is still passed through _clip, so the real value is redacted back to {{NAME}} before it reaches logs.
4. Spec validation (spec_loader.py + CLI)
Without validation, a typo like {{ADMIN_PASSWROD}} is silently typed literally. Add an optional check:
def load_spec(path, *, env=None, known_placeholders: Collection[str] | None = None) -> Story
def load_spec_text(text, *, source="<string>", env=None, known_placeholders=None) -> Story
After parsing the raw YAML (or after validation), scan string values for {{NAME}}:
- Validate test_data recursively.
- Validate acceptance_criteria[].expect values.
- Recommended: validate all string values in the spec, since {{...}} is reserved for placeholders.
- If known_placeholders is None, skip (keeps library/tests backward compatible).
- If unknown, raise SpecError with the path and guidance:
Invalid spec specs/reg.yaml:
  - test_data.admin_password: unknown placeholder {{ADMIN_PASSWROD}};
    add SECRET_ADMIN_PASSWROD to .env or use a literal value
Wire the CLI:
story = load_spec(spec, known_placeholders=redactor.placeholder_names)
in both cli.generate and cli.run. Both already build the redactor before loading the spec.
Optional hardening
Refuse ${SECRET_*} references in specs, because that would inline the real secret into Story.test_data and expose it to the LLM/logs. Tell the user to use {{NAME}} instead. This is a small guard in _expand_env.
5. Prompt update (agent/prompts.py)
The system prompt currently says only {{TEST_USERNAME}} and {{TEST_PASSWORD}} are placeholders. Update it to describe the general rule:
- Test data may contain {{NAME}} placeholders. Pass the placeholder text
  exactly as shown; the tool substitutes the real value at typing time.
  Never type, guess or print a real credential.
Keep the existing built-in names as examples. No changes to the generator prompt are strictly required, but it should also say “use placeholders exactly as shown”.
6. Documentation
- .env.example: add a SECRET_<NAME> section with one example.
- README §3.4: explain that {{NAME}} now resolves from:
- built-ins TEST_USERNAME, TEST_PASSWORD, GOOGLE_API_KEY
- any SECRET_<NAME> in .env
- README §4: document that SECRET_* values are substituted at typing/assertion time and redacted everywhere else.
- Emphasise: use {{...}} for secrets; use ${...} only for non-secret values.
7. Tests
- Config
- SECRET_ADMIN_PASSWORD populates extra_secrets.
- Lowercase suffix normalises to uppercase.
- Empty value is skipped.
- Invalid name / built-in collision / duplicate normalised name raise ConfigError.
- repr() and model_dump_json() do not leak the value.
- Redactor
- from_settings registers {{ADMIN_PASSWORD}}.
- substitute returns the real value.
- redact replaces it in text and preserves the placeholder.
- placeholder_names is correct.
- Assertions
- assert_text / assert_url with a placeholder in expected pass against the real value.
- Spec loader
- Known placeholder passes.
- Unknown placeholder raises SpecError with a clear path.
- CLI
- generate and run pass known placeholders to load_spec.
- Fixture
- Update isolated_cwd to clear all SECRET_* env keys so developer machines cannot affect tests.
8. Caveats to document
- A short/common secret value (e.g. SECRET_ROLE=admin) will be redacted everywhere, including page observations. Use high-entropy values for real secrets.
- {{...}} becomes a reserved syntax. Use ${...} only for non-secret values.
- Empty SECRET_FOO= is treated as unset; spec validation will report it if used.
- Existing .env files and specs keep working unchanged.
Recommended decisions
1. Prefix: fixed SECRET_ (simplest and safest). A configurable prefix is possible but unnecessary.
2. Case: normalise suffixes to uppercase and require {{UPPER_NAME}}.
3. Unknown placeholders: hard error in the CLI; optional/no-op in library calls.
4. Assertion substitution: include it — without it, {{NAME}} in expect does not work.
5. Stale approved cases: optionally validate case data at run start too, so a hand-edited cases.json cannot type an unknown placeholder literally.
If you confirm the SECRET_<NAME> convention and the hard-error choice, this is the change set I’d implement next.