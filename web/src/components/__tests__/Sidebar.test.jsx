import React from 'react';
import {cleanup,fireEvent,render,screen,within} from '@testing-library/react';
import {afterEach,expect,test,vi} from 'vitest';
import Sidebar from '../Sidebar';

afterEach(cleanup);
test('mobile navigation has named common actions and all research tools remain reachable',()=>{
  const navigate=vi.fn();render(<Sidebar activePage="daily-picks" onNavigate={navigate}/>);
  const mobile=screen.getByRole('navigation',{name:'常用导航'});
  expect(within(mobile).getByRole('button',{name:'推荐'})).toHaveAttribute('aria-current','page');
  fireEvent.click(within(mobile).getByRole('button',{name:'持仓'}));
  expect(navigate).toHaveBeenLastCalledWith('long-term-investing');
  fireEvent.click(within(mobile).getByRole('button',{name:'更多'}));
  const dialog=screen.getByRole('dialog',{name:'全部功能'});
  fireEvent.click(within(dialog).getByRole('button',{name:'策略回测'}));
  expect(navigate).toHaveBeenCalledWith('quant-backtest');
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});
