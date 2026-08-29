import React from 'react';
import { render } from '@testing-library/react';
import { expect, it } from 'vitest';
import BrickChart from '../BrickChart';

const data = [
  { time: '2026-08-06', value: 72, is_red: true },
  { time: '2026-08-07', value: 75, is_red: true },
  { time: '2026-08-08', value: 71, is_red: false },
  { time: '2026-08-09', value: 74, is_red: true },
];

it('renders only brick points inside the K-line visible range', () => {
  const { container } = render(
    <BrickChart
      data={data}
      visibleRange={{ from: '2026-08-07', to: '2026-08-08' }}
    />,
  );

  const renderedDates = [...container.querySelectorAll('[data-brick-time]')]
    .map(element => element.getAttribute('data-brick-time'));

  expect(renderedDates).toEqual(['2026-08-07', '2026-08-08']);
});

it('renders each value as a floating brick anchored to the previous value', () => {
  const { container } = render(<BrickChart data={data} />);
  const bricks = [...container.querySelectorAll('[data-brick-body]')];

  expect(bricks).toHaveLength(4);
  expect(bricks[1]).toHaveAttribute('data-start-value', '72');
  expect(bricks[1]).toHaveAttribute('data-end-value', '75');
  expect(bricks[1]).toHaveAttribute('data-direction', 'up');
  expect(bricks[2]).toHaveAttribute('data-start-value', '75');
  expect(bricks[2]).toHaveAttribute('data-end-value', '71');
  expect(bricks[2]).toHaveAttribute('data-direction', 'down');
  expect(container.querySelector('path')).toBeNull();
});

it('anchors the first visible brick to the preceding unfiltered value', () => {
  const { container } = render(
    <BrickChart
      data={data}
      visibleRange={{ from: '2026-08-07', to: '2026-08-08' }}
    />,
  );

  const firstVisibleBrick = container.querySelector('[data-brick-body]');
  expect(firstVisibleBrick).toHaveAttribute('data-start-value', '72');
  expect(firstVisibleBrick).toHaveAttribute('data-end-value', '75');
});

it('keeps the minimum value label clear of the start date', () => {
  const { container } = render(<BrickChart data={data} />);
  const minimumLabel = container.querySelectorAll('.brick-chart__axis')[1];
  const startDate = container.querySelector('.brick-chart__date');

  expect(minimumLabel.getAttribute('y')).not.toBe(startDate.getAttribute('y'));
});
