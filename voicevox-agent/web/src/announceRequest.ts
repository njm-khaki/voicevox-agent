import { speakerIdFromSelection } from "./speaker";

export type AnnounceMode = "generate" | "direct";

export type AnnounceBody = {
  prompt?: string;
  text?: string;
  speaker_id: number | null;
  speed_scale: number;
  use_search?: boolean;
};

/**
 * 読み上げリクエストのボディを組み立てる。
 * 生成モードは prompt (+ 検索可否)、直接読み上げモードは text のみを送る
 * (API 側で prompt/text は排他、生成専用パラメータは直接モードでは指定不可)。
 */
export function buildAnnounceBody(
  mode: AnnounceMode,
  prompt: string,
  text: string,
  speakerSelection: string,
  useSearch: boolean,
): AnnounceBody {
  const speaker_id = speakerIdFromSelection(speakerSelection);
  if (mode === "direct") {
    return { text, speaker_id, speed_scale: 1.0 };
  }
  return { prompt, speaker_id, speed_scale: 1.0, use_search: useSearch };
}
