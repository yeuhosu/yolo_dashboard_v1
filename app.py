# ライブラリのインポート
import streamlit as st
import pandas as pd
import datetime as _dt
from datetime import date

from data_manager import (
    get_sheet_data,
    add_workout_data,
    update_workout_data,
    delete_workout_data,
    RESULT_OK,
    RESULT_STALE,
    RESULT_ERROR,
)

from mod.calendar_colors import parse_parts, get_day_color, get_part_color, PART_COLOR_MAP

import html
import pathlib


# ---------------------------------------------------------------------------
# 日本時間の「今日」
#   date.today() はサーバーの時計で決まる。Streamlit Cloud のサーバーは UTC
#   （日本時間 −9時間）で動いているため、日本時間の 0:00〜8:59 に記録すると
#   「前日」扱いになってしまう。そこでアプリ内の「今日」は必ず today_jst() から取る。
#   日本には夏時間が無いので、タイムゾーンデータが無くても使える固定の +9時間で十分。
# ---------------------------------------------------------------------------
JST = _dt.timezone(_dt.timedelta(hours=9), "JST")


def today_jst() -> date:
    """日本時間での今日の日付を返す（date.today() の代わりに必ずこちらを使う）"""
    return _dt.datetime.now(JST).date()


# --- CSS / styling helpers ---
def inject_global_css():
    css_path = pathlib.Path(__file__).resolve().parent / "static" / "styles.css"
    css = css_path.read_text(encoding="utf-8")
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)


def day_button_css(button_key: str, color: str) -> str:
    # ボタンごとにst.markdownすると要素が増えて重くなるため、ルール文字列だけ返してまとめて注入する
    return f"""
        .st-key-{button_key} button {{
            background-color: {color} !important;
            color: white !important;
            font-weight: 600;
            border-radius: 10px;
            padding: 8px 6px;
        }}
    """


st.set_page_config(page_title="Training Logger", layout="centered")

# ページ全体のCSSを適用
inject_global_css()

st.title("My-Fitness-Log")

# データ取得
df = get_sheet_data()

# --- タブの作成 ---
tab1, tab2, tab3 = st.tabs(["記録入力", "カレンダー", "全履歴"])

PART_OPTIONS = ["胸", "背中", "脚", "肩", "上腕2頭", "上腕3頭", "腹筋", "有酸素"]
CARDIO_PART = "有酸素"
NEW_EXERCISE_LABEL = "＋ 新しい種目を追加"

def _get_part_color(part_str):
    parts = parse_parts(part_str)
    if not parts:
        return "#D1D5DB"
    return get_part_color(parts[0])

def clear_form_state():
    for key in [
        "date_input",
        "exercise_choice",
        "new_exercise_input",
        "weight_input",
        "reps_input",
        "parts_input",
        "duration_input",
        "calories_input",
        "note_input",
        "edit_row_index",
        "edit_expected",
        "editing_mode",
        "autofill_target",
    ]:
        st.session_state.pop(key, None)


def normalize_date(value):
    if isinstance(value, str):
        try:
            return _dt.date.fromisoformat(value)
        except Exception:
            return today_jst()
    return value


def get_latest_record_map(dataframe: pd.DataFrame) -> dict:
    if "Exercise" not in dataframe.columns or dataframe.empty:
        return {}

    records = dataframe.copy()
    records = records.dropna(subset=["Exercise"])
    records["Exercise"] = records["Exercise"].astype(str).str.strip()
    records = records[records["Exercise"] != ""]

    if records.empty:
        return {}

    if "RowIndex" in records.columns:
        records = records.sort_values(["Date", "RowIndex"], ascending=[False, False], kind="mergesort")
    else:
        records = records.sort_values(["Date"], ascending=False, kind="mergesort")

    latest_map = {}
    for _, row in records.iterrows():
        exercise = str(row["Exercise"]).strip()
        if exercise not in latest_map:
            latest_map[exercise] = row
    return latest_map

def get_best_record_map(dataframe: pd.DataFrame) -> dict:
    """種目ごとに『直近にその種目を行った日』の中で、重量×回数が最大の記録を返す"""
    if "Exercise" not in dataframe.columns or dataframe.empty:
        return {}

    records = dataframe.copy()
    records = records.dropna(subset=["Exercise"])
    records["Exercise"] = records["Exercise"].astype(str).str.strip()
    records = records[records["Exercise"] != ""]

    if records.empty:
        return {}

    def _to_float(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0

    records["_score"] = records.apply(
        lambda r: _to_float(r.get("Weight", 0)) * _to_float(r.get("Reps", 0)), axis=1
    )

    # 日付を比較可能な形式にしておく（文字列日付でも安全に最新判定するため）
    try:
        records["_date_sort"] = pd.to_datetime(records["Date"])
    except Exception:
        records["_date_sort"] = records["Date"]

    best_map = {}
    for exercise, group in records.groupby("Exercise"):
        # ① その種目を最後に行った日付を特定
        latest_date = group["_date_sort"].max()
        # ② その日付の記録だけに絞り込む
        latest_day_group = group[group["_date_sort"] == latest_date]

        # ③ 同じ日に複数セットある場合は、RowIndexがあればそれで、無ければ元の順序で並べて
        #    スコア（重量×回数）が最大の行を選ぶ
        if "RowIndex" in latest_day_group.columns:
            latest_day_group = latest_day_group.sort_values(
                ["_score", "RowIndex"], ascending=[False, False], kind="mergesort"
            )
        else:
            latest_day_group = latest_day_group.sort_values(
                ["_score"], ascending=[False], kind="mergesort"
            )

        best_map[exercise] = latest_day_group.iloc[0]
    return best_map

def calculate_streak(event_dates: set) -> int:
    """今日または昨日を起点に、連続して記録がある日数を数える"""
    if not event_dates:
        return 0

    today = today_jst()
    if today in event_dates:
        cursor = today
    elif (today - _dt.timedelta(days=1)) in event_dates:
        # 今日はまだ記録していなくても、昨日までの連続は維持する
        cursor = today - _dt.timedelta(days=1)
    else:
        return 0

    streak = 0
    while cursor in event_dates:
        streak += 1
        cursor -= _dt.timedelta(days=1)
    return streak


# URLのクエリ名 → (session_stateのキー, 型)
# スマホの画面ロック等で接続が切れても、URLに残した値から入力途中の内容を復元する
DRAFT_PARAM_MAP = {
    "part": ("parts_input", str),
    "ex": ("exercise_choice", str),
    "w": ("weight_input", float),
    "r": ("reps_input", int),
    "dur": ("duration_input", float),
    "cal": ("calories_input", float),
}


def restore_draft_from_url():
    """新しいセッションの最初の1回だけ、URLの値を入力欄に戻す"""
    if st.session_state.get("_draft_restored"):
        return
    st.session_state["_draft_restored"] = True

    for param, (key, cast) in DRAFT_PARAM_MAP.items():
        raw = st.query_params.get(param)
        if raw is None or key in st.session_state:
            continue
        try:
            value = cast(raw)
        except (TypeError, ValueError):
            continue
        if key == "parts_input" and value not in PART_OPTIONS:
            continue
        st.session_state[key] = value

    # 重量等もURLから戻せた場合は、種目の自動入力で上書きしないようにする
    restored_values = [
        _to_number(st.query_params.get(p)) for p in ("w", "r", "dur", "cal")
    ]
    if "ex" in st.query_params and any(restored_values):
        st.session_state["autofill_target"] = st.session_state.get("exercise_choice")


def sync_draft_to_url():
    """現在の入力内容をURLに書き戻す（変わった値だけ）"""
    if st.session_state.get("editing_mode"):
        return

    for param, (key, cast) in DRAFT_PARAM_MAP.items():
        value = st.session_state.get(key)
        if value is None or value == "" or value == NEW_EXERCISE_LABEL:
            if param in st.query_params:
                del st.query_params[param]
            continue
        text = f"{value:g}" if isinstance(value, float) else str(value)
        if st.query_params.get(param) != text:
            st.query_params[param] = text


def _to_number(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def format_set(row) -> str:
    if str(row.get("Part", "")).strip() == CARDIO_PART:
        return f"{_to_number(row.get('Duration')):g}分 {_to_number(row.get('Calories')):g}kcal"
    return f"{_to_number(row.get('Weight')):g}kg×{int(_to_number(row.get('Reps')))}回"


def get_exercise_history(dataframe: pd.DataFrame, exercise: str):
    """種目の（前回の日付, 前回のセット一覧, 今日のセット一覧）を返す"""
    if not exercise or "Exercise" not in dataframe.columns or dataframe.empty:
        return None, [], []

    records = dataframe[dataframe["Exercise"].astype(str).str.strip() == exercise].copy()
    records["_date_sort"] = pd.to_datetime(records["Date"], errors="coerce").dt.date
    records = records.dropna(subset=["_date_sort"])
    if records.empty:
        return None, [], []

    sort_cols = ["_date_sort", "RowIndex"] if "RowIndex" in records.columns else ["_date_sort"]
    records = records.sort_values(sort_cols, kind="mergesort")

    today = today_jst()
    today_rows = [row for _, row in records[records["_date_sort"] == today].iterrows()]
    past = records[records["_date_sort"] < today]
    if past.empty:
        return None, [], today_rows

    last_date = past["_date_sort"].max()
    last_rows = [row for _, row in past[past["_date_sort"] == last_date].iterrows()]
    return last_date, last_rows, today_rows

# ---------------------------------------------------------------------------
# 削除の確認ダイアログ
#   削除の流れ:
#     ① 一覧の「削除」ボタン → request_delete() が対象を session_state["_confirm_delete"] に保存
#     ② 再実行時、render_record_section() が対象を見つけて confirm_delete_dialog() を開く
#     ③ ダイアログで「削除する」→ 行ずれを確認したうえで削除 →対象を消して再実行（ダイアログが閉じる）
#        「キャンセル」/ × / 外側タップ → 対象を消すだけ
#   対象は「閉じるまで」session_state に残しておく。
#   開いた瞬間に消してしまうと、ダイアログ内のボタンを押したときの再実行で
#   対象が見つからず、ボタンの操作が無視されることがあるため。
# ---------------------------------------------------------------------------
def _clear_delete_target():
    """削除対象を忘れる（ダイアログを再表示させないため）"""
    st.session_state.pop("_confirm_delete", None)


# on_dismiss: ×や外側のタップで閉じた場合も対象を消し、次の再実行で再表示されないようにする
@st.dialog("記録の削除", on_dismiss=_clear_delete_target)
def confirm_delete_dialog(target: dict):
    """削除してよいかを確認するダイアログ

    target: request_delete() が保存した辞書
        row_index: シート上の行番号 / date・exercise: 行ずれ確認用 / summary: 表示用のセット内容
    """
    st.write("この記録を削除しますか？")
    # 種目名などはユーザー入力なので、記号でMarkdownやHTMLが崩れないようエスケープして表示する
    st.markdown(
        f"**{html.escape(str(target['date']))}　{html.escape(str(target['exercise']))}**"
        f"　{html.escape(target['summary'])}"
    )
    col_ok, col_cancel = st.columns(2)
    with col_ok:
        if st.button("削除する", type="primary", use_container_width=True):
            with st.spinner("削除中..."):
                # 日付・種目も渡し、シート上の行がずれていないか確認してから削除する
                result = delete_workout_data(
                    target["row_index"], target["date"], target["exercise"]
                )
            # 成功・行ずれのどちらでもダイアログは閉じる
            # （通信エラーのときだけ開いたままにして、もう一度押せるようにする）
            if result != RESULT_ERROR:
                _clear_delete_target()
            if result == RESULT_OK:
                st.toast("削除しました。")
                st.rerun()  # KPIやカレンダーにも反映させるため、アプリ全体を再実行
            elif result == RESULT_STALE:
                # 再実行するとこの場のエラー表示は消えるため、次の描画で出すメッセージとして預けておく
                st.session_state["_flash_error"] = (
                    "シートの内容が変わっていたため、削除を中止しました。"
                    "最新の一覧を確認してください。"
                )
                st.rerun()
            # RESULT_ERROR の場合は data_manager 側のエラー表示をダイアログ内に残す
    with col_cancel:
        if st.button("キャンセル", use_container_width=True):
            _clear_delete_target()
            st.rerun()  # ダイアログを閉じる


@st.fragment
def render_record_section(df: pd.DataFrame):
    """部位・種目の選択や編集ではこの部分だけ再実行し、カレンダー等は描き直さない"""
    # 再実行をまたいで出したいエラー（行ずれで中止した場合など）
    # st.rerun() の直前に st.error() を出しても再実行で消えてしまうため、
    # session_state["_flash_error"] に預けておき、ここで1回だけ表示して消す
    flash_error = st.session_state.pop("_flash_error", None)
    if flash_error:
        st.error(flash_error)

    restore_draft_from_url()
    for _key, _val in st.session_state.pop("_pending_state_update", {}).items():
        st.session_state[_key] = _val

    # --- ① まず部位を選択（フォームの外＝選ぶと即座に種目候補が絞り込まれる）---
    part_selected = st.selectbox(
        "部位",
        PART_OPTIONS,
        index=None,
        placeholder="部位を選択してください",
        key="parts_input",
        help="部位を選ぶと、その部位で過去に記録した種目だけが種目リストに表示されます。",
    )
    is_cardio = part_selected == CARDIO_PART

    # --- ② 選んだ部位でExerciseを絞り込み ---
    def _row_matches_part(row_part_str, selected_part):
        row_parts = {p.strip() for p in str(row_part_str).split(",") if p.strip()}
        return selected_part in row_parts

    if part_selected and "Part" in df.columns and not df.empty:
        filtered_df = df[df["Part"].apply(lambda x: _row_matches_part(x, part_selected))]
    else:
        filtered_df = df  # 部位未選択の場合は全種目を表示

    if "Exercise" in filtered_df.columns and not filtered_df.empty:
        existing_exercises = sorted(
            {str(e).strip() for e in filtered_df["Exercise"].dropna() if str(e).strip()}
        )
    else:
        existing_exercises = []

    exercise_options = [NEW_EXERCISE_LABEL] + existing_exercises

    # 以前に選択していた種目を優先して表示し、無い場合だけ初期値にフォールバックする
    current_exercise_choice = st.session_state.get("exercise_choice")
    if current_exercise_choice in exercise_options:
        exercise_index = exercise_options.index(current_exercise_choice)
    else:
        # 候補に無い値が残っているとselectboxがエラーになるため消しておく
        st.session_state.pop("exercise_choice", None)
        exercise_index = 0 if exercise_options else None

    # --- ③ 種目→重量・回数・時間・カロリー・部位を自動入力するコールバック ---
    def _apply_exercise_autofill(set_part: bool = True):
        exercise_name = st.session_state.get("exercise_choice")
        if not exercise_name or exercise_name == NEW_EXERCISE_LABEL:
            return

        latest_record_map = get_latest_record_map(df)
        if exercise_name not in latest_record_map:
            return

        latest_record = latest_record_map[exercise_name]
        row_is_cardio = str(latest_record.get("Part", "")).strip() == CARDIO_PART

        if row_is_cardio:
            # 有酸素は「重量×回数」の指標が使えないため、直近の記録を使う
            target_record = latest_record
        else:
            best_record_map = get_best_record_map(df)
            target_record = best_record_map.get(exercise_name, latest_record)

        try:
            weight_default = float(target_record.get("Weight", 0) or 0)
        except (TypeError, ValueError):
            weight_default = 0.0
        try:
            reps_default = int(target_record.get("Reps", 0) or 0)
        except (TypeError, ValueError):
            reps_default = 0
        try:
            duration_default = float(target_record.get("Duration", 0) or 0)
        except (TypeError, ValueError):
            duration_default = 0.0
        try:
            calories_default = float(target_record.get("Calories", 0) or 0)
        except (TypeError, ValueError):
            calories_default = 0.0

        part_list = [
            p.strip() for p in str(target_record.get("Part", "")).split(",") if p.strip()
        ]

        st.session_state["weight_input"] = weight_default
        st.session_state["reps_input"] = reps_default
        st.session_state["duration_input"] = duration_default
        st.session_state["calories_input"] = calories_default
        if set_part and part_list and part_list[0] in PART_OPTIONS:
            st.session_state["parts_input"] = part_list[0]
        st.session_state["autofill_target"] = exercise_name

    exercise_choice = st.selectbox(
        "種目名",
        exercise_options,
        index=exercise_index,
        key="exercise_choice",
        on_change=_apply_exercise_autofill,
    )

    # 再接続などで種目だけ残り、自動入力が走っていない場合は補完する
    # （部位のselectboxは描画済みなので部位は書き換えない）
    if (
        exercise_choice
        and exercise_choice != NEW_EXERCISE_LABEL
        and st.session_state.get("autofill_target") != exercise_choice
        and not st.session_state.get("editing_mode")
    ):
        _apply_exercise_autofill(set_part=False)

    # --- 選択中の種目の「前回」と「今日」のセット ---
    if exercise_choice and exercise_choice != NEW_EXERCISE_LABEL:
        last_date, last_sets, today_sets = get_exercise_history(df, exercise_choice)
        if last_date:
            last_line = f"前回 {last_date.month}/{last_date.day}: " + " / ".join(
                format_set(r) for r in last_sets
            )
        else:
            last_line = "前回: 記録なし"
        if today_sets:
            today_line = f"今日: {len(today_sets)}セット済　" + " / ".join(
                format_set(r) for r in today_sets
            )
        else:
            today_line = "今日: まだ記録なし"
        st.markdown(
            f"""
            <div class="record-card" style="border-left-color:{_get_part_color(part_selected or '')};">
                <div class="record-meta">{last_line}</div>
                <div class="record-meta">{today_line}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    # --- ここで、キー付きウィジェットのデフォルト値を「まだ無い場合だけ」設定 ---
    st.session_state.setdefault("date_input", today_jst())
    st.session_state.setdefault("new_exercise_input", "")
    st.session_state.setdefault("weight_input", 0.0)
    st.session_state.setdefault("reps_input", 0)
    st.session_state.setdefault("duration_input", 0.0)
    st.session_state.setdefault("calories_input", 0.0)
    st.session_state.setdefault("note_input", "")

    st.caption("※ 以前に記録した種目を選ぶと、内容が自動で入ります")

    with st.form("training_form", clear_on_submit=False):
        col1, col2 = st.columns(2)
        with col1:
            date_val = st.date_input("日付", key="date_input")
            new_exercise = st.text_input(
                "新しい種目名（「＋ 新しい種目を追加」を選んだ場合に入力）",
                key="new_exercise_input",
            )
        with col2:
            if is_cardio:
                duration = st.number_input(
                    "時間（分）",
                    min_value=0.0,
                    step=1.0,
                    key="duration_input",
                )
                calories = st.number_input(
                    "消費カロリー (kcal)",
                    min_value=0.0,
                    step=10.0,
                    key="calories_input",
                )
            else:
                weight = st.number_input(
                    "重量 (kg)",
                    min_value=0.0,
                    step=0.25,
                    key="weight_input",
                )
                reps = st.number_input(
                    "回数",
                    min_value=0,
                    step=1,
                    key="reps_input",
                )

        note = st.text_input("メモ", key="note_input")

        editing_mode = bool(st.session_state.get("editing_mode", False))
        submit_label = "更新する" if editing_mode else "記録を保存"
        submitted = st.form_submit_button(submit_label)

        if submitted:
            if exercise_choice == NEW_EXERCISE_LABEL:
                exercise = new_exercise.strip()
            else:
                exercise = exercise_choice

            if not part_selected:
                st.error("「部位」を選択してください。")
            elif not exercise:
                st.error("「種目名」を入力（または選択）してください。")
            elif is_cardio and duration <= 0:
                st.error("「時間（分）」を入力してください。")
            elif not is_cardio and (weight <= 0 and reps <= 0):
                st.error("「重量」と「回数」の両方を入力してください。")
            else:
                if is_cardio:
                    weight_val, reps_val = 0, 0
                    duration_val, calories_val = duration, calories
                else:
                    weight_val, reps_val = weight, reps
                    duration_val, calories_val = 0, 0

                data_row = [
                    str(date_val),
                    exercise,
                    weight_val,
                    reps_val,
                    part_selected,
                    note,
                    duration_val,
                    calories_val,
                ]
                row_index = st.session_state.get("edit_row_index")
                # 「編集」を押した時点の日付・種目（start_edit で保存）。行ずれの確認に使う
                expected_date, expected_exercise = st.session_state.get("edit_expected", ("", ""))

                with st.spinner("保存中..."):
                    if editing_mode and row_index is not None:
                        # 更新: シート上の行が編集開始時と同じ記録か確認してから上書きする
                        result = update_workout_data(
                            int(row_index), data_row, expected_date, expected_exercise
                        )
                        ok = result == RESULT_OK
                    else:
                        # 新規追加: 末尾に足すだけなので行ずれの心配は無い
                        result = None
                        ok = add_workout_data(data_row)

                # 保存結果の通知と状態リセット
                if result == RESULT_STALE:
                    # 行がずれていた（他の端末で行が追加・削除された等）。
                    # 別の行を上書きしないよう中止し、編集モードを抜けて最新のデータで描き直す。
                    # 入力欄の値は残すので、必要なら一覧から「編集」を選び直せばよい
                    st.session_state["editing_mode"] = False
                    st.session_state["edit_row_index"] = None
                    st.session_state.pop("edit_expected", None)
                    st.session_state["_flash_error"] = (
                        "シートの内容が変わっていたため、更新を中止しました。"
                        "最新の一覧から、もう一度「編集」を選んでください。"
                    )
                    st.rerun()
                elif ok:
                    st.toast("記録しました。" if not editing_mode else "更新しました。")

                    st.session_state["editing_mode"] = False
                    st.session_state["edit_row_index"] = None

                    if exercise_choice == NEW_EXERCISE_LABEL:
                        st.session_state["_pending_state_update"] = {
                            "exercise_choice": exercise,
                            "new_exercise_input": "",
                            "autofill_target": exercise,
                        }

                    st.rerun()
                else:
                    st.error("保存に失敗しました。")

    st.divider()
    st.subheader("直近の記録")

    def start_edit(row_index, row):
        st.session_state["edit_row_index"] = int(row_index)
        # 保存時に「この行がまだ同じ記録か」を確かめるため、日付と種目を覚えておく
        st.session_state["edit_expected"] = (row.get("Date", ""), row.get("Exercise", ""))
        st.session_state["editing_mode"] = True
        st.session_state["date_input"] = normalize_date(row.get("Date", today_jst()))
        st.session_state["exercise_choice"] = str(row.get("Exercise", ""))
        st.session_state["new_exercise_input"] = ""
        st.session_state["weight_input"] = float(row.get("Weight", 0) or 0)
        st.session_state["reps_input"] = int(row.get("Reps", 0) or 0)
        st.session_state["duration_input"] = float(row.get("Duration", 0) or 0)
        st.session_state["calories_input"] = float(row.get("Calories", 0) or 0)

        row_parts = [p.strip() for p in str(row.get("Part", "")).split(",") if p.strip()]
        st.session_state["parts_input"] = (
            row_parts[0] if row_parts and row_parts[0] in PART_OPTIONS else None
        )

        st.session_state["note_input"] = str(row.get("Note", ""))
        st.session_state["autofill_target"] = str(row.get("Exercise", ""))

    def request_delete(row_index, row):
        """「削除」ボタンのコールバック。すぐには消さず、確認ダイアログの対象として覚える"""
        # コールバック内ではダイアログを開けないため、対象だけ覚えて本体（下の処理）で開く
        st.session_state["_confirm_delete"] = {
            "row_index": int(row_index),          # シート上の行番号
            "date": row.get("Date", ""),          # 行ずれ確認用＋表示用
            "exercise": row.get("Exercise", ""),  # 行ずれ確認用＋表示用
            "summary": format_set(row),           # 表示用（例: 60kg×10回）
        }

    # 削除対象が覚えられていれば確認ダイアログを開く
    # （対象はダイアログ側で「削除する」「キャンセル」「×」のどれかが押されたときに消える）
    delete_target = st.session_state.get("_confirm_delete")
    if delete_target:
        confirm_delete_dialog(delete_target)

    if not df.empty and "Date" in df.columns:
        recent_df = df.copy()
        if "RowIndex" in recent_df.columns:
            recent_df = recent_df.sort_values(["Date", "RowIndex"], ascending=[False, False], kind="mergesort")
        else:
            recent_df = recent_df.sort_values("Date", ascending=False, kind="mergesort")
        recent_df = recent_df.head(8)
        for _, row in recent_df.iterrows():
            row_index = row.get("RowIndex")
            row_color = _get_part_color(row.get("Part", ""))

            if str(row.get("Part", "")).strip() == CARDIO_PART:
                meta = f"⏱ {row.get('Duration', '')}分　🔥 {row.get('Calories', '')}kcal"
            else:
                meta = f"🏋 {row.get('Weight', '')}kg × {row.get('Reps', '')}回"

            note_html = (
                f'<div class="record-note">📝 {row.get("Note", "")}</div>'
                if str(row.get("Note", "")).strip()
                else ""
            )

            st.markdown(
                f"""
                <div class="record-card" style="border-left-color:{row_color};">
                    <div class="record-top">
                        <span class="exercise-name">{row.get('Exercise', '')}</span>
                        <span class="badge" style="background-color:{row_color};">{row.get('Part', '')}</span>
                    </div>
                    <div class="record-meta">{row.get('Date', '')}　・　{meta}</div>
                    {note_html}
                </div>
                """,
                unsafe_allow_html=True,
            )

            col_edit, col_delete = st.columns(2)
            with col_edit:
                st.button(
                    "編集",
                    key=f"edit-{row_index}",
                    use_container_width=True,
                    on_click=start_edit,
                    args=(row_index, row),
                )
            with col_delete:
                st.button(
                    "削除",
                    key=f"delete-{row_index}",
                    use_container_width=True,
                    on_click=request_delete,
                    args=(row_index, row),
                )

    else:
        st.info("まだ記録がありません。")

    sync_draft_to_url()


# 筋トレ記録入力タブ
with tab1:
    # --- KPIサマリー ---
    if not df.empty and "Date" in df.columns:
        try:
            date_series = pd.to_datetime(df["Date"]).dt.date
        except Exception:
            date_series = pd.Series([], dtype="object")

        event_date_set = set(date_series.unique())
        week_start = today_jst() - _dt.timedelta(days=6)
        week_days_trained = len({d for d in event_date_set if d >= week_start})

        today = today_jst()
        month_days_trained = len({
            d for d in event_date_set
            if d.year == today.year and d.month == today.month
        })

        streak = calculate_streak(event_date_set)
    else:
        week_days_trained = 0
        month_days_trained = 0
        streak = 0

    with st.container(key="kpi_summary"):
        col_a, col_b, col_c = st.columns(3)
        with col_a:
            st.metric("今週の日数", f"{week_days_trained}日")
        with col_b:
            st.metric("今月の日数", f"{month_days_trained}日")
        with col_c:
            st.metric("連続記録", f"{streak}日", help="今日または昨日までの連続トレーニング日数")

    st.divider()

    render_record_section(df)

# --- タブ2: カレンダー ---
with tab2:
    import calendar as _cal

    event_dates = set()
    day_parts_map = {}
    if "Date" in df.columns and not df.empty:
        # カレンダー描画前にその日の部位を集計して色を決める
        for _, row in df.iterrows():
            date_str = str(row.get("Date", "")).strip()
            if not date_str:
                continue
            day_parts_map.setdefault(date_str, []).extend(parse_parts(row.get("Part", "")))
        
        try:
            event_dates = set(pd.to_datetime(df["Date"]).dt.date.astype(str).unique())
        except Exception:
            event_dates = set(df["Date"].astype(str).unique())

    today = _dt.datetime.now(JST)
    year = st.session_state.get("cal_year", today.year)
    month = st.session_state.get("cal_month", today.month)

    cal = _cal.Calendar(firstweekday=6)
    month_days = cal.monthdayscalendar(year, month)

    prev_month = (month - 1) or 12
    prev_year = year - 1 if month == 1 else year
    next_month = month + 1 if month < 12 else 1
    next_year = year + 1 if month == 12 else year

    # ナビゲーション行（コンパクトCSSの対象外＝ゆったり表示）
    nav_cols = st.columns([1, 2, 1])
    with nav_cols[0]:
        if st.button("◀ 前の月", use_container_width=True):
            st.session_state["cal_year"] = prev_year
            st.session_state["cal_month"] = prev_month
            st.rerun()
    with nav_cols[1]:
        st.markdown(
            f"<h4 style='text-align:center; margin:0.4rem 0;'>{year}年{month}月</h4>",
            unsafe_allow_html=True,
        )
    with nav_cols[2]:
        if st.button("次の月 ▶", use_container_width=True):
            st.session_state["cal_year"] = next_year
            st.session_state["cal_month"] = next_month
            st.rerun()

    # ここから下だけ「カレンダーグリッド」として囲む
    day_css_rules = []
    with st.container(key="calendar_grid"):
        weekday_cols = st.columns(7)
        for wcol, wname in zip(weekday_cols, ["日", "月", "火", "水", "木", "金", "土"]):
            wcol.markdown(
                f"<div style='text-align:center;font-weight:600;color:#888'>{wname}</div>",
                unsafe_allow_html=True,
            )

        for week in month_days:
            cols = st.columns(7, gap="small")
            for i, d in enumerate(week):
                col = cols[i]
                if d == 0:
                    col.write("")
                    continue

                date_str = f"{year:04d}-{month:02d}-{d:02d}"
                has_event = date_str in event_dates
                day_parts = day_parts_map.get(date_str, [])
                day_color = get_day_color(day_parts) if has_event else "#F3F4F6"

                button_key = f"day-{date_str}"
                day_css_rules.append(day_button_css(button_key, day_color))

                with col:
                    clicked = st.button(str(d), key=button_key, use_container_width=True)

                if clicked:
                    st.session_state["clicked_date"] = date_str
                    st.rerun()

    st.markdown(f"<style>{''.join(day_css_rules)}</style>", unsafe_allow_html=True)

    st.divider()
    legend_html = "".join(
            f"<span style='display:inline-flex; align-items:center; gap:3px; margin:2px 4px 2px 0; font-size:0.72rem; color:#444;'>"
            f"<span style='width:7px; height:7px; border-radius:999px; background-color:{color}; display:inline-block;'></span>"
            f"{part}</span>"
            for part, color in PART_COLOR_MAP.items()
        )

    st.markdown(
        f"<div style='display:flex; flex-wrap:wrap; align-items:center; margin:6px 0 4px 0;'>{legend_html}</div>",
        unsafe_allow_html=True,
    )

    selected_date = st.session_state.get("clicked_date", None)
    if selected_date:
        st.subheader(f"📅 {selected_date} の記録")
        try:
            day_df = df[pd.to_datetime(df["Date"]).dt.date.astype(str) == selected_date]
        except Exception:
            day_df = df[df["Date"].astype(str) == selected_date]

        if not day_df.empty:
            display_cols = [c for c in ["Exercise", "Weight", "Reps", "Part", "Note", "Duration", "Calories"] if c in day_df.columns]
            st.table(day_df[display_cols])
        else:
            st.info("この日はトレーニング記録がありません。")
    else:
        st.caption("日付をクリックすると、その日の記録が表示されます。赤色のマスがトレーニング実施日です。")


# --- タブ3: 全履歴 ---
with tab3:
    st.subheader("トレーニング履歴")
    if not df.empty:
        history_df = df.copy()
        if "RowIndex" in history_df.columns:
            history_df = history_df.drop(columns=["RowIndex"])
        st.dataframe(history_df.sort_values("Date", ascending=False), width=1000)
    else:
        st.info("まだ記録がありません。")