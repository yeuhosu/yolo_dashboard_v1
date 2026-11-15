import gspread
import pandas as pd
import streamlit as st

SPREADSHEET_NAME = "거인화 4일버전 ver1.0"
WORKSHEET_NAME = "raw_data"


def get_gc():
    return gspread.service_account_from_dict(st.secrets["gcp"])


@st.cache_resource
def _get_worksheet():
    # 認証とシートのオープンは毎回やらず、プロセス内で使い回す
    return get_gc().open(SPREADSHEET_NAME).worksheet(WORKSHEET_NAME)


def normalize_dataframe_columns(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty and len(df.columns) == 0:
        return df

    normalized_df = df.copy()
    normalized_df.columns = [col.strip() if isinstance(col, str) else col for col in normalized_df.columns]

    # 2. Calories列の空文字や不正な値を数値に変換し、失敗したものは NaN（または0）にする
    if "Calories" in normalized_df.columns:
        normalized_df["Calories"] = pd.to_numeric(
            normalized_df["Calories"].astype(str).str.strip(), errors="coerce"
        ).fillna(0)  # 欠損値を0にする場合
    # Duration列など、他の数値列で同じエラーが起きる可能性がある場合は一緒に処理すると安全です
    if "Duration" in normalized_df.columns:
        normalized_df["Duration"] = pd.to_numeric(
            normalized_df["Duration"].astype(str).str.strip(),
            errors="coerce",
        )

    return normalized_df


@st.cache_data(ttl=600, show_spinner=False)
def _load_records() -> pd.DataFrame:
    # 例外はここで握りつぶさない（失敗時の空データをキャッシュしないため）
    data = _get_worksheet().get_all_records()
    df = pd.DataFrame(data)
    df = normalize_dataframe_columns(df)
    if not df.empty:
        df["RowIndex"] = list(range(2, len(df) + 2))
    return df


def _invalidate_cache():
    _load_records.clear()


def get_sheet_data():
    try:
        df = _load_records()
        st.session_state["_last_good_df"] = df
        return df
    except Exception as e:
        # 接続が切れていた等で認証情報が古くなっている可能性があるので作り直す
        _get_worksheet.clear()
        last_good = st.session_state.get("_last_good_df")
        if last_good is not None:
            st.warning(f"最新データの読み込みに失敗したため、前回のデータを表示しています: {e}")
            return last_good
        st.error(f"読み込みエラー: {e}")
        return pd.DataFrame()


def add_workout_data(data_list):
    try:
        _get_worksheet().append_row(data_list)
        _invalidate_cache()
        return True
    except Exception as e:
        _get_worksheet.clear()
        st.error(f"書き込みエラー: {e}")
        return False


# ---------------------------------------------------------------------------
# 更新・削除の結果を表す定数
#   True/False だけだと「通信エラーで失敗した」のか「行がずれていたので
#   わざと止めた」のかを呼び出し側で区別できないため、3種類に分けて返す。
# ---------------------------------------------------------------------------
RESULT_OK = "ok"        # 正常に更新・削除できた
RESULT_STALE = "stale"  # シートの行がずれていた（別の行を書き換えないよう中止した）
RESULT_ERROR = "error"  # 通信エラーなどで失敗した（エラー表示は関数内で行う）


def _row_matches(ws, row_index, expected_date, expected_exercise) -> bool:
    """書き換える直前に、その行がまだ画面で選んだ記録（日付・種目）と同じか確認する

    なぜ必要か:
        画面の RowIndex は「データを読み込んだ時点」の行番号で、最大10分キャッシュされる。
        その間に行が削除・追加されると行番号がずれ、そのまま delete_rows / update すると
        狙った記録とは別の行を消したり上書きしたりしてしまう。
        （例: スマホで削除ボタンを2回タップ → 2回目で隣の記録が消える）

    Parameters:
        ws: 対象のワークシート
        row_index (int): 書き換えようとしているシート上の行番号（1始まり、1行目は見出し）
        expected_date: 画面で選んだ記録の日付
        expected_exercise: 画面で選んだ記録の種目名

    Returns:
        bool: 日付と種目の両方が一致すれば True（＝書き換えてよい）
    """
    # 見出し行と対象行を1回のAPI呼び出しでまとめて取得する（APIの回数制限対策）
    header_range, row_range = ws.batch_get(["1:1", f"{row_index}:{row_index}"])
    # 行が存在しない（シート末尾より下）場合は空リストが返るので、空として扱う
    header = [str(h).strip() for h in (header_range[0] if header_range else [])]
    row = row_range[0] if row_range else []

    def _cell(col_name, fallback_pos):
        # 見出しから列の位置を探す。見つからなければ、保存時の列順（A=日付, B=種目）を使う
        pos = header.index(col_name) if col_name in header else fallback_pos
        # 末尾の空セルは返ってこないことがあるため、範囲外なら空文字とする
        return str(row[pos]).strip() if pos < len(row) else ""

    # 数値と文字列の違い（例: 100 と "100"）を吸収するため、文字列にして比較する
    return (
        _cell("Date", 0) == str(expected_date).strip()
        and _cell("Exercise", 1) == str(expected_exercise).strip()
    )


def update_workout_data(row_index, data_list, expected_date, expected_exercise):
    """指定した行を data_list の内容で上書きする

    expected_date / expected_exercise は「編集」を押した時点のその行の日付・種目。
    シート上の行がこれと違っていたら、別の記録を上書きしないよう中止して RESULT_STALE を返す。
    """
    try:
        ws = _get_worksheet()
        # ① 書き換える前に、行がずれていないか確認する
        if not _row_matches(ws, row_index, expected_date, expected_exercise):
            # ずれていた＝手元のキャッシュが古いので、次回の表示で最新を読み直させる
            _invalidate_cache()
            return RESULT_STALE
        # ② A列から順に、data_list の長さ分だけその行を上書きする
        end_col = gspread.utils.rowcol_to_a1(1, len(data_list)).rstrip("1")
        range_name = f"A{row_index}:{end_col}{row_index}"
        ws.update(range_name=range_name, values=[data_list])
        # ③ シートが変わったのでキャッシュを捨てる
        _invalidate_cache()
        return RESULT_OK
    except Exception as e:
        # 認証切れなどの可能性があるので、シートへの接続も作り直させる
        _get_worksheet.clear()
        st.error(f"更新エラー: {e}")
        return RESULT_ERROR


def delete_workout_data(row_index, expected_date, expected_exercise):
    """指定した行を削除する

    expected_date / expected_exercise は「削除」を押した時点のその行の日付・種目。
    シート上の行がこれと違っていたら、別の記録を消さないよう中止して RESULT_STALE を返す。
    """
    try:
        ws = _get_worksheet()
        # ① 消す前に、行がずれていないか確認する（2回タップ対策もここで効く）
        if not _row_matches(ws, row_index, expected_date, expected_exercise):
            # ずれていた＝手元のキャッシュが古いので、次回の表示で最新を読み直させる
            _invalidate_cache()
            return RESULT_STALE
        # ② 一致したときだけ削除する
        ws.delete_rows(row_index)
        # ③ 下の行が1つずつ上にずれるので、キャッシュを捨てて行番号を振り直させる
        _invalidate_cache()
        return RESULT_OK
    except Exception as e:
        # 認証切れなどの可能性があるので、シートへの接続も作り直させる
        _get_worksheet.clear()
        st.error(f"削除エラー: {e}")
        return RESULT_ERROR
