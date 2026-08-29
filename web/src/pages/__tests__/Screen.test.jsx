import { describe, expect, it } from 'vitest';

import { SCREEN_RULES } from '../Screen';


describe('选股规则', () => {
  it('提供双上五复合策略入口', () => {
    expect(SCREEN_RULES).toContain('双上五');
  });

  it('不再提供 Tepu 和周线B1', () => {
    expect(SCREEN_RULES).not.toContain('Tepu');
    expect(SCREEN_RULES).not.toContain('周线B1');
  });
});
