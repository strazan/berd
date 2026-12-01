export interface CardRun {
  card: string;
  seconds: number;
}

export interface CardFrame {
  detail: string;
  fastest: CardRun;
  slower: CardRun[];
}

export const cardFrame: CardFrame = {
  detail:
    'Singularity, Fig.\u00a01 · Cycles · 2560 × 1440 · 150 samples · one worker · from the submit to the frame · 1\u00a0December\u00a02026',
  fastest: { card: 'RTX PRO 6000', seconds: 287.7 },
  slower: [
    { card: 'L40S', seconds: 383.7 },
    { card: 'A10', seconds: 1066.8 },
  ],
};
