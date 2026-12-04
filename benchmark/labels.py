"""Manual labels for the benchmark (see LABELING_RUBRIC.md).

Each bug label names the introducing PR, the fixing PR (to locate the mined candidate), the
ground-truth locations at the introducing PR's head, a category, a written explanation and a
label confidence. Labels were written by Claude after reading both diffs; low-confidence or
debatable items are marked ``review=True`` and are excluded from headline metrics.
"""

from __future__ import annotations

# (repo, intro_pr, fix_pr, [(file, [lines])], category, confidence, explanation, needs_review)
BUGS: list[tuple[str, int, int, list[tuple[str, list[int]]], str, str, str, bool]] = [
    ("encode/django-rest-framework", 4035, 4041,
     [("rest_framework/authentication.py", [10, 23])], "logic", "high",
     "Imports `text_types` from django.utils.six, which does not exist (the name is `text_type`). "
     "Importing rest_framework.authentication raises ImportError.", False),
    ("encode/django-rest-framework", 8979, 9283,
     [("rest_framework/serializers.py", [613, 614, 615, 616, 692, 693, 694, 695, 696, 697])], "logic", "medium",
     "ListSerializer now asserts len(data) == len(instance) and assigns child.instance by index. Valid bulk "
     "updates where the payload is a subset or differently ordered fail or validate against the wrong "
     "instance; the change was reverted after regression reports.", False),
    ("jd/tenacity", 679, 694,
     [("tenacity/__init__.py", [411]), ("tenacity/asyncio/__init__.py", [145, 146, 147])], "logic", "high",
     "Removes the `if self.wait:` guard. Retrying(wait=None) or wait=0 (e.g. sum([]) of strategies) now "
     "calls None/0 on the first retry and raises TypeError outside the attempt's try/except.", False),
    ("jd/tenacity", 253, 258,
     [("tenacity/__init__.py", [435])], "logic", "high",
     "Deprecated Retrying.call() invokes self.__call__(self, *args, **kwargs): `self` is passed twice "
     "(shifting the wrapped function's arguments) and the result is not returned.", False),
    ("marshmallow-code/marshmallow", 2894, 2901,
     [("src/marshmallow/fields.py", [2068, 2069])], "logic", "high",
     "Constant passes load_default through Field.__init__, which rejects load_default together with "
     "required=True, so fields.Constant(x, required=True) raises ValueError at schema definition.", False),
    ("sqlfluff/sqlfluff", 2998, 3435,
     [("src/sqlfluff/rules/L027.py", [76, 80, 81, 82, 83, 84, 85, 86, 87, 88])], "logic", "medium",
     "The new qualified-alias check only considers aliases visible in the current select; valid "
     "references (e.g. to outer-query or other scoped aliases) are reported as errors. Reverted for "
     "false positives reported by users.", False),
    ("encode/uvicorn", 597, 730,
     [("uvicorn/config.py", [205])], "logic", "high",
     "asgi_version looks up self.interface in {'asgi2','asgi3'}; with --interface wsgi this raises "
     "KeyError while building the scope, crashing every WSGI request.", False),
    ("arrow-py/arrow", 592, 599,
     [("setup.py", [3, 10])], "dependency", "high",
     "setup.py imports `arrow` to read __version__, which imports python-dateutil before it is "
     "installed, so installing from source fails in a clean environment.", False),
    ("encode/django-rest-framework", 749, 1216,
     [("rest_framework/serializers.py", [37, 39])], "error_handling", "medium",
     "NestedValidationError assigns self.messages, which Django 1.6's ValidationError exposes as a "
     "read-only property, raising AttributeError instead of reporting nested errors.", False),
    ("psf/black", 4332, 4339,
     [("src/blib2to3/pgen2/tokenize.py", [625, 626, 627, 628])], "logic", "medium",
     "The new condition only emits a STRING token when not inside an f-string, so complete string "
     "literals inside f-string replacement fields (STATE_IN_BRACES) are mis-tokenized and crash "
     "formatting.", False),
    ("urllib3/urllib3", 544, 563,
     [("urllib3/_collections.py", [23, 224, 226, 228, 229, 230])], "logic", "high",
     "HTTPHeaderDict.add only keeps more than two values for cookie headers; for any other repeated "
     "header the third value replaces the stored pair, silently dropping earlier values.", False),
    ("arrow-py/arrow", 604, 621,
     [("arrow/factory.py", [144])], "logic", "high",
     "get(tzinfo='US/Pacific') with a string is treated as 'not a tzinfo instance' and falls into the "
     "wrong branch, so string time zones passed as a kwarg are no longer honoured.", False),
    ("encode/django-rest-framework", 9360, 9712,
     [("rest_framework/serializers.py", [1477])], "logic", "medium",
     "unique_together fields are compared with the serializer's field names instead of the model's, "
     "so serializers with SerializerMethodField or renamed fields get wrong/missing unique validators.",
     False),
    ("encode/starlette", 1322, 1675,
     [("starlette/routing.py", [149])], "logic", "high",
     "compile_path strips everything after ':' in the trailing segment for every path (intended for "
     "host patterns with ports), so routes whose path contains ':' no longer match.", False),
    ("fastapi/fastapi", 12117, 12194,
     [("fastapi/dependencies/utils.py", [786])], "logic", "high",
     "Form values are stored under field.name instead of field.alias, so form fields declared with an "
     "alias are not found during validation.", False),
    ("encode/uvicorn", 1177, 1313,
     [("uvicorn/supervisors/basereload.py", [48, 49])], "logic", "medium",
     "The reloader stops watching as soon as the child process exits (e.g. an exception at import), "
     "instead of waiting for a file change and restarting it.", False),
    ("fastapi/fastapi", 637, 899,
     [("fastapi/utils.py", [62, 66])], "logic", "medium",
     "The cloned response model is created from __config__ only and gets the original __validators__ "
     "copied over, so validators run against a model that lacks the original fields/base and break.",
     False),
    ("fastapi/fastapi", 1031, 1074,
     [("fastapi/routing.py", [62, 64, 66, 67, 68])], "logic", "medium",
     "With exclude_unset, the response model is dumped with .dict(exclude_unset=...) but without "
     "by_alias, so models using field aliases fail response validation.", False),
    ("encode/starlette", 984, 1106,
     [("starlette/routing.py", [38, 39, 40])], "logic", "medium",
     "functools.partial objects are only unwrapped on Python < 3.8, but iscoroutinefunction does not "
     "see through partials of bound/class methods on 3.8+, so such async handlers are run as sync.",
     False),
    ("encode/starlette", 186, 1264,
     [("starlette/middleware/sessions.py", [6, 34])], "error_handling", "high",
     "Only BadTimeSignature/SignatureExpired are caught; a tampered or unsigned session cookie raises "
     "BadSignature, which propagates and returns HTTP 500 instead of starting an empty session.", False),
    ("marshmallow-code/marshmallow", 911, 963,
     [("marshmallow/fields.py", [396])], "logic", "medium",
     "Nested.unknown defaults to RAISE, overriding the nested schema's own `unknown` setting even when "
     "the Nested field did not specify one.", False),
    ("encode/starlette", 2211, 2231,
     [("starlette/middleware/base.py", [13, 14])], "dependency", "medium",
     "Imports `exceptiongroup` on Python < 3.11 although it is not a declared dependency, so importing "
     "BaseHTTPMiddleware raises ImportError when that backport is not installed.", False),
    ("fastapi/fastapi", 435, 489,
     [("fastapi/openapi/utils.py", [52, 203, 209])], "api_contract", "high",
     "Response keys are upper-cased, turning the OpenAPI 'default' response into 'DEFAULT', which is "
     "invalid OpenAPI and does not match the lowercase 'default' entry in status_code_ranges.", False),
    ("encode/django-rest-framework", 2215, 2224,
     [("rest_framework/serializers.py", [589, 608])], "logic", "high",
     "raise_errors_on_nested_writes references `validated_attrs`, which is not defined anywhere, so "
     "any create()/update() on a serializer with a nested or dotted-source field raises NameError.",
     False),
    ("encode/django-rest-framework", 8970, 9973,
     [("rest_framework/fields.py", [712, 714, 716])], "error_handling", "high",
     "to_representation tests `value in self.TRUE_VALUES` (a set); unhashable values such as lists or "
     "dicts raise TypeError instead of falling back to bool(value).", False),
    ("encode/django-rest-framework", 4764, 6980,
     [("rest_framework/serializers.py", [308, 309, 310, 311, 312])], "logic", "medium",
     "Declared fields are collected by walking direct bases in reverse instead of the MRO, so with "
     "multiple inheritance a field overridden in one base can be replaced by another base's field.",
     False),
    ("python-attrs/attrs", 1187, 1319,
     [("src/attr/_make.py", [2384, 2385])], "logic", "high",
     "kw_only_args entries already contain defaults (e.g. 'x=attr_dict[...]'), so building "
     "'%s=%s' % (kw_arg, kw_arg) yields invalid code and class creation fails with SyntaxError when "
     "__attrs_pre_init__ takes arguments and kw_only attributes have defaults.", False),
    ("encode/httpx", 1338, 2038,
     [("httpx/_models.py", [662, 663])], "logic", "medium",
     "Headers.update assigns each raw item via __setitem__, so repeated headers in the update (e.g. "
     "several Set-Cookie) collapse to the last value.", False),
    ("more-itertools/more-itertools", 71, 148,
     [("more_itertools/more.py", [162, 163, 165, 166, 167, 168, 171, 173, 175, 176])], "logic", "high",
     "peekable slicing special-cases negative indices and start > stop by adjusting `stop`, which "
     "returns wrong items for slices such as p[-3:] or reversed ranges compared with list slicing.",
     False),
    ("urllib3/urllib3", 949, 973,
     [("urllib3/exceptions.py", [208, 209, 210])], "error_handling", "medium",
     "IncompleteRead passes a formatted message as httplib's `partial` argument, so .partial and "
     ".expected are wrong and the exception's repr is misleading.", False),
    ("encode/httpx", 1021, 2669,
     [("httpx/_transports/asgi.py", [151])], "error_handling", "medium",
     "With raise_app_exceptions=False the exception is still re-raised whenever the app fails before "
     "completing the response, so the option does not suppress app exceptions as documented.", False),
    ("encode/django-rest-framework", 6851, 6944,
     [("rest_framework/schemas/openapi.py", [388])], "logic", "high",
     "'required' is now omitted when empty, but the PATCH branch still does `del content['required']`, "
     "raising KeyError for serializers without required fields.", False),
    ("hynek/structlog", 427, 620,
     [("src/structlog/stdlib.py", [749])], "logic", "high",
     "The special kwarg is spelled 'stackLevel'; logging's keyword is 'stacklevel', so a stack level "
     "passed through the event dict is never forwarded correctly.", False),
    ("encode/django-rest-framework", 6711, 6837,
     [("rest_framework/views.py", [359])], "error_handling", "high",
     "max(throttle_durations) raises TypeError on Python 3 when any throttle's wait() returns None "
     "(e.g. after a rate change).", False),
    ("encode/django-rest-framework", 3008, 4338,
     [("rest_framework/fields.py", [691])], "error_handling", "high",
     "`':' in data` raises TypeError for non-string input (e.g. an integer), producing HTTP 500 instead "
     "of a validation error.", False),
    ("marshmallow-code/marshmallow", 1254, 1301,
     [("src/marshmallow/fields.py", [1103, 1108])], "error_handling", "medium",
     "`raise self.fail(...) from exc`: fail() raises the ValidationError itself, so the `from exc` "
     "clause never applies and the exception chain is lost.", False),
    ("encode/django-rest-framework", 5187, 6909,
     [("rest_framework/routers.py", [42])], "logic", "high",
     "`if ('{' and '}') in url_path` evaluates to `'}' in url_path`, so paths containing only '{' are "
     "not escaped.", False),
    ("fastapi/fastapi", 21, 29,
     [("fastapi/encoders.py", [18])], "error_handling", "medium",
     "Accesses obj.Config.json_encoders directly; models with a custom Config lacking json_encoders "
     "raise AttributeError during encoding.", False),
    ("psf/black", 5606, 5621,
     [("src/black/linegen.py", [2241, 2242])], "logic", "medium",
     "Invisible-parentheses normalisation is now applied to parenthesized tuple targets too, which "
     "makes Black crash on multi-line parenthesized tuple assignment targets.", False),
]

# (repo, pr) of PRs used as clean examples (mined by `mine.py --clean`, skimmed manually)
CLEAN: list[tuple[str, int]] = [
    ("encode/httpx", 3418), ("encode/httpx", 3373),
    ("encode/starlette", 2815), ("encode/starlette", 2701),
    ("encode/uvicorn", 2636), ("encode/uvicorn", 1976),
    ("python-attrs/attrs", 1320), ("python-attrs/attrs", 1303),
    ("urllib3/urllib3", 3572), ("urllib3/urllib3", 3459),
    ("encode/django-rest-framework", 9338), ("encode/django-rest-framework", 8925),
    ("jd/tenacity", 342),
    ("hynek/structlog", 689), ("hynek/structlog", 628),
    ("marshmallow-code/marshmallow", 2111),
    ("arrow-py/arrow", 1048),
    ("fastapi/fastapi", 12099),
    ("psf/black", 4189), ("psf/black", 3877),
    ("more-itertools/more-itertools", 988),
    ("Textualize/rich", 3332), ("Textualize/rich", 2678),
    ("pallets/click", 2818), ("pallets/click", 2788),
    ("pallets/werkzeug", 2413),
    ("pallets/flask", 5049), ("pallets/flask", 4672),
    ("pallets/jinja", 1465), ("pallets/jinja", 1564),
]
