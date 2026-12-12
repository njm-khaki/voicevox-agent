// 汎用的な話題プリセット。選択するとプロンプト欄にテンプレートが反映される (編集も可能)。
// 検索グラウンディングは話題によらず既定でONのため、ここでは扱わない (画面のチェックボックスで切替)。
export type Topic = { id: string; label: string; prompt: string };

export const TOPICS: Topic[] = [
  { id: "news", label: "今日のニュース",
    prompt: "今日の主要なニュースを調べて、重要なものを3つほど、読み上げに適した形で簡潔に伝えてください" },
  { id: "weather", label: "今日の天気",
    prompt: "東京の今日の天気を調べて、気温と降水確率、服装の目安を伝えてください（地域名は書き換えて使ってください）" },
  { id: "sports", label: "スポーツニュース",
    prompt: "今日のスポーツニュースを調べて、注目の試合結果や話題を2〜3つ伝えてください" },
  { id: "markets", label: "市況（株価・為替）",
    prompt: "今日の株式市場と円相場の動きを調べて、全体の傾向を短く伝えてください" },
  { id: "anniversary", label: "今日は何の日",
    prompt: "今日が何の日か（記念日や過去の出来事）を調べて、面白いものを1〜2つ紹介してください" },
  { id: "health", label: "健康ワンポイント",
    prompt: "季節に合った健康のワンポイントアドバイスを、読み上げに適した形で伝えてください" },
  { id: "trivia", label: "雑学・豆知識",
    prompt: "思わず誰かに話したくなる雑学を1つ、理由や背景も含めて紹介してください" },
  { id: "cheer", label: "励ましのメッセージ",
    prompt: "今日を頑張る人への、温かい励ましのメッセージを伝えてください" },
];

export function topicById(id: string | null): Topic | undefined {
  return TOPICS.find(t => t.id === id);
}
