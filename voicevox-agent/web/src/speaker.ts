// キャラクター選択の値 ("": ランダム) を API の speaker_id に変換する
export function speakerIdFromSelection(sel: string): number | null {
  return sel === "" ? null : Number(sel);
}
