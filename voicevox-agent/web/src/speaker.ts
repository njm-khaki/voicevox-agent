// キャラクター選択の値 ("": ランダム) を API の speaker_id に変換する
export function speakerIdFromSelection(sel: string): number | null {
  // URLクエリ等の不正な値で NaN を送らないよう、非負整数以外はランダム (null) 扱いにする
  if (!/^\d+$/.test(sel)) return null;
  return Number(sel);
}
