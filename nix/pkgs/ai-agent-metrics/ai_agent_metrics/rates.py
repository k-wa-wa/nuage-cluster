"""モデル単価定義 (rates.yaml) の読み込み・バリデーション・モデル照合"""

import datetime
import math
import os
import re
import sys
import time
import yaml

from .context import normalize_identifier, normalize_model_name

EFFORT_AND_VARIANT_SUFFIX_RE = re.compile(
    r"-(?:high|medium|low|minimal|standard|light|max|xhigh|thinking|latest|\d{8})$"
)
VALID_RATE_KEYS = {"input", "output", "cache_read", "cache_creation"}
DATE_STR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

RATES_ENV_VAR = "AI_METRICS_RATES_FILE"
DEFAULT_ETC_RATES_PATH = "/etc/ai-agent-metrics/rates.yaml"

_LOGGED_DEV_RATES_FALLBACK = False


def _local_today() -> datetime.date:
    """ホストのローカルタイムゾーンにおける現在日付を返す"""
    return datetime.datetime.now().astimezone().date()


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML マッピング内の重複キーおよび曖昧な 8 進・60 進数値表記を拒否する SafeLoader"""

    def _construct_safe_int(self, node):
        raw = str(self.construct_scalar(node)).strip()
        if ":" in raw:
            raise ValueError(f"60進数表記の数値は使用できない: {raw!r}")
        unsigned = raw.lstrip("+-")
        if unsigned.startswith(("0x", "0X", "0o", "0O", "0b", "0B")) or (
            len(unsigned) > 1 and unsigned.startswith("0")
        ):
            raise ValueError(f"8進数・16進数・2進数・先頭0付きの整数は使用できない: {raw!r}")
        return self.construct_yaml_int(node)

    def _construct_safe_float(self, node):
        raw = str(self.construct_scalar(node)).strip()
        if ":" in raw:
            raise ValueError(f"60進数表記の数値は使用できない: {raw!r}")
        return self.construct_yaml_float(node)

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"expected a mapping node, but found {node.id}",
                node.start_mark,
            )
        self.flatten_mapping(node)
        mapping = {}
        seen_typed_keys: set[tuple[type, object]] = set()
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                hash(key)
            except TypeError as exc:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found unacceptable key ({exc})",
                    key_node.start_mark,
                ) from exc
            # Python の dict は True == 1 となるため、型も含めて重複を検出する
            typed_key = (type(key), key)
            if typed_key in seen_typed_keys or key in mapping:
                raise ValueError(f"YAML に重複したキーが存在する: {key!r}")
            seen_typed_keys.add(typed_key)
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


_UniqueKeySafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:float",
    re.compile(r"^[-+]?[0-9][0-9_]*[eE][-+]?[0-9]+$"),
    list("-+0123456789"),
)
_UniqueKeySafeLoader.add_constructor("tag:yaml.org,2002:int", _UniqueKeySafeLoader._construct_safe_int)
_UniqueKeySafeLoader.add_constructor("tag:yaml.org,2002:float", _UniqueKeySafeLoader._construct_safe_float)


def _parse_rate_date(raw_date: object, field_name: str) -> datetime.date:
    """単価期間の日付値（datetime.date または YYYY-MM-DD 文字列）を検証する"""
    # datetime.datetime は datetime.date のサブクラスであるため明示的に拒否する
    if isinstance(raw_date, datetime.datetime):
        raise ValueError(f"{field_name} に時刻付き日時 (datetime) は指定できない ({raw_date})")
    if isinstance(raw_date, datetime.date):
        return raw_date
    if isinstance(raw_date, str):
        if not DATE_STR_RE.match(raw_date):
            raise ValueError(f"{field_name} の日付形式が YYYY-MM-DD ではない ({raw_date})")
        try:
            return datetime.date.fromisoformat(raw_date)
        except ValueError as e:
            raise ValueError(f"{field_name} に存在しない日付が指定されている ({raw_date})") from e
    raise ValueError(f"{field_name} の日付型が不正である ({type(raw_date).__name__}: {raw_date!r})")


def _parse_rate_number(raw_val: object) -> float:
    """単価値を非負の有限浮動小数点数として検証する（bool を明示的に拒否）"""
    if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
        raise ValueError(f"単価が数値ではない ({raw_val!r})")
    val = float(raw_val)
    if not math.isfinite(val) or val < 0:
        raise ValueError(f"単価に負数または非有限値は指定できない ({val})")
    return val


def _parse_rate_mapping(model_key: str, raw_mapping: dict, *, allow_period_keys: bool) -> dict[str, float]:
    """単価項目のマッピングを検証し {rate_key: float} を返す"""
    parsed: dict[str, float] = {}
    for k, v in raw_mapping.items():
        if not isinstance(k, str):
            raise ValueError(f"モデル '{model_key}' のキーが文字列ではない ({k!r})")
        if allow_period_keys and k in ("from", "until"):
            continue
        if k not in VALID_RATE_KEYS:
            raise ValueError(f"モデル '{model_key}' に未知の単価項目キーがある ({k})")
        parsed[k] = _parse_rate_number(v)
    return parsed


def _finalize_period_item(model_key: str, raw_period: object) -> dict[str, object]:
    """期間エントリの構造・必須フィールド・日付整合性・単価項目有無を検証する"""
    if not isinstance(raw_period, dict):
        raise ValueError(f"モデル '{model_key}' の期間エントリが辞書型ではない ({raw_period!r})")

    item_rates = _parse_rate_mapping(model_key, raw_period, allow_period_keys=True)
    from_date = _parse_rate_date(raw_period["from"], "from") if "from" in raw_period else None
    until_date = _parse_rate_date(raw_period["until"], "until") if "until" in raw_period else None

    if from_date is None and until_date is None:
        raise ValueError(f"モデル '{model_key}' の期間エントリに from と until の両方が省略されている")
    if isinstance(from_date, datetime.date) and isinstance(until_date, datetime.date) and from_date > until_date:
        raise ValueError(
            f"モデル '{model_key}' の適用期間で from ({from_date}) が until ({until_date}) より後になっている"
        )
    if not item_rates:
        raise ValueError(f"モデル '{model_key}' の期間エントリに単価項目が定義されていない")

    return {"from": from_date, "until": until_date, "rates": item_rates}


def _validate_period_overlaps(model_key: str, periods: list[dict[str, object]]) -> None:
    """同一モデル内の期間エントリに重複（オーバーラップ）が無いことを検証する"""
    sorted_items = sorted(
        periods,
        key=lambda item: (
            item["from"] if isinstance(item["from"], datetime.date) else datetime.date.min,
            item["until"] if isinstance(item["until"], datetime.date) else datetime.date.max,
        ),
    )
    for prev, curr in zip(sorted_items, sorted_items[1:]):
        prev_until = prev["until"]
        curr_from = curr["from"]
        if not isinstance(prev_until, datetime.date) or not isinstance(curr_from, datetime.date) or curr_from <= prev_until:
            raise ValueError(f"モデル '{model_key}' の適用期間が重複している")


def parse_rates_yaml(content: str) -> dict[str, dict[str, float] | list[dict[str, object]]]:
    """
    PyYAML を用いてモデル単価定義 YAML をパースし、スキーマと期間整合性を検証する。
    フラット形式（全期間共通）とリスト形式（from/until による日付範囲指定）をサポートする。
    """
    try:
        data = yaml.load(content, Loader=_UniqueKeySafeLoader)
    except yaml.YAMLError as e:
        raise ValueError(f"YAML 構文エラー: {e}") from e

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"単価定義のトップレベルはマッピングでなければならない ({type(data).__name__})")

    rates: dict[str, dict[str, float] | list[dict[str, object]]] = {}
    normalized_models: dict[str, str] = {}

    for raw_model_key, raw_entry in data.items():
        if not isinstance(raw_model_key, str):
            raise ValueError(f"トップレベルのモデル名が文字列ではない ({raw_model_key!r})")
        model_key = raw_model_key.strip()
        if not model_key:
            raise ValueError("モデル名が空である")
        if model_key in rates:
            raise ValueError(f"モデル定義が重複している ({model_key})")
        norm_model_key = normalize_identifier(model_key)
        if norm_model_key in normalized_models:
            raise ValueError(
                f"正規化後のモデル名が '{normalized_models[norm_model_key]}' と重複している ({model_key})"
            )
        normalized_models[norm_model_key] = model_key

        if isinstance(raw_entry, dict):
            parsed_rates = _parse_rate_mapping(model_key, raw_entry, allow_period_keys=False)
            if not parsed_rates:
                raise ValueError(f"モデル '{model_key}' に単価項目が定義されていない")
            rates[model_key] = parsed_rates
        elif isinstance(raw_entry, list):
            if not raw_entry:
                raise ValueError(f"モデル '{model_key}' に単価項目が定義されていない")
            periods = [_finalize_period_item(model_key, item) for item in raw_entry]
            _validate_period_overlaps(model_key, periods)
            rates[model_key] = periods
        else:
            raise ValueError(f"モデル '{model_key}' に単価項目が定義されていない")

    return rates


def resolve_rate_for_date(
    rate_entry: dict[str, float] | list[dict[str, object]],
    target_date: datetime.date | None = None,
) -> dict[str, float] | None:
    """単価定義エントリ（フラット辞書または日付範囲リスト）から指定日に適用される単価辞書を返す"""
    if isinstance(rate_entry, dict):
        return rate_entry
    if not isinstance(rate_entry, list):
        return None
    if target_date is None:
        target_date = _local_today()
    for period in rate_entry:
        if not isinstance(period, dict):
            continue
        from_date = period.get("from")
        until_date = period.get("until")
        if isinstance(from_date, str):
            from_date = datetime.date.fromisoformat(from_date)
        if isinstance(until_date, str):
            until_date = datetime.date.fromisoformat(until_date)
        if from_date is not None and target_date < from_date:
            continue
        if until_date is not None and target_date > until_date:
            continue
        period_rates = period.get("rates")
        if isinstance(period_rates, dict):
            return period_rates
    return None


def load_rates(path: str) -> dict[str, dict[str, float] | list[dict[str, object]]]:
    """指定されたパスから rates.yaml を読み込んでパースする"""
    if not path or not os.path.exists(path):
        raise RuntimeError(f"単価定義ファイルが存在しない: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        return parse_rates_yaml(content)
    except Exception as e:
        raise RuntimeError(f"単価定義ファイル読み込み失敗 ({path}): {e}") from e


def build_rate_norm_map(rates: dict[str, object]) -> dict[str, str]:
    """rates キーの正規化マップを構築（例: gemini-3.8-flash -> gemini-3-8-flash）"""
    norm_map: dict[str, str] = {}
    for k in rates:
        norm_map[k.lower()] = k
        norm_map[normalize_identifier(k)] = k
    return norm_map


def match_model_rate_key(
    model: str,
    rates: dict[str, object],
    norm_map: dict[str, str] | None = None,
) -> str | None:
    """
    モデル名（例: gemini-3-8-flash-high, claude-opus-5-5-low, Gemini 3.8 Flash (High)）を正規化し、
    rates 辞書内の対応するモデルキー（例: gemini-3.8-flash, claude-opus-5-5）を返す。
    未定義の場合は None を返す。
    """
    if not model or not rates:
        return None

    raw = model.strip()
    if not raw or raw == "unknown":
        return None

    if raw in rates:
        return raw

    if norm_map is None:
        norm_map = build_rate_norm_map(rates)

    base_raw = raw.split("@", 1)[0].strip()
    candidate = normalize_model_name(base_raw)
    if candidate in norm_map:
        return norm_map[candidate]

    curr = candidate
    while True:
        next_curr = EFFORT_AND_VARIANT_SUFFIX_RE.sub("", curr)
        if next_curr == curr or not next_curr:
            break
        curr = next_curr
        if curr in norm_map:
            return norm_map[curr]

    return None


def format_usd(val: float) -> str:
    """USD コスト値を Prometheus 出力用の浮動小数点文字列に整形"""
    rounded = round(float(val), 10)
    if rounded == 0.0:
        return "0.0"
    s = f"{rounded:.10f}".rstrip("0")
    if s.endswith("."):
        s += "0"
    return s


def _find_repo_rates_file() -> str | None:
    """開発用リポジトリ内の nix/hosts/atelier/rates.yaml を探索する"""
    rel_path = os.path.join("nix", "hosts", "atelier", "rates.yaml")
    seen: set[str] = set()
    for base in (os.path.dirname(os.path.abspath(__file__)), os.getcwd()):
        curr = os.path.abspath(base)
        while True:
            candidate = os.path.join(curr, rel_path)
            if candidate not in seen:
                seen.add(candidate)
                if os.path.exists(candidate):
                    return candidate
            parent = os.path.dirname(curr)
            if parent == curr:
                break
            curr = parent
    return None


def default_rates_file() -> str:
    """利用可能な既定の単価定義ファイルパスを判定 ($AI_METRICS_RATES_FILE -> /etc/ai-agent-metrics/rates.yaml -> リポジトリ内の nix/hosts/atelier/rates.yaml)"""
    global _LOGGED_DEV_RATES_FALLBACK
    env_path = os.environ.get(RATES_ENV_VAR)
    if env_path:
        return env_path
    etc_path = DEFAULT_ETC_RATES_PATH
    if os.path.exists(etc_path):
        return etc_path
    repo_path = _find_repo_rates_file()
    if repo_path is not None:
        if not _LOGGED_DEV_RATES_FALLBACK:
            _LOGGED_DEV_RATES_FALLBACK = True
            print(
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 情報: {etc_path} が存在しないため、開発用の単価定義を使用する: {repo_path}",
                file=sys.stderr,
            )
        return repo_path
    return etc_path
