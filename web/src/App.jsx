import React, { useEffect, useState } from 'react';
import Sidebar from './components/Sidebar';
import ErrorBoundary from './components/ErrorBoundary';
import Dashboard from './pages/Dashboard';
import Research from './pages/Research';
import Portfolio from './pages/Portfolio';
import LongTermInvesting from './pages/LongTermInvesting';
import Screen from './pages/Screen';
import News from './pages/News';
import Record from './pages/Record';
import Review from './pages/Review';
import Calibration from './pages/Calibration';
import QuantOverview from './pages/quant/QuantOverview';
import QuantBacktest from './pages/quant/QuantBacktest';
import QuantScreener from './pages/quant/QuantScreener';
import QuantStockCompare from './pages/quant/QuantStockCompare';
import PaperHoldings from './pages/quant/PaperHoldings';
import DailyPicks from './pages/DailyPicks';

function locationPage() {
    const params = new URLSearchParams(window.location.search);
    return params.has('picks') ? 'daily-picks' : params.has('invest') ? 'long-term-investing' : params.get('page') || 'dashboard';
}

export default function App() {
  const [activePage, setActivePage] = useState(locationPage);
  useEffect(()=>{
    const read=()=>setActivePage(locationPage());
    window.addEventListener('popstate',read);
    return()=>window.removeEventListener('popstate',read);
  },[]);
  const navigate = page => {
    const url = new URL(window.location.href);
    for(const key of ['report','pick','view','q','from','to','asset','decision','offset','code'])url.searchParams.delete(key);
    if (page === 'long-term-investing') {
      if (!url.searchParams.has('invest')) url.searchParams.set('invest','overview');
    } else {
      url.searchParams.delete('invest');
    }
    if (page === 'daily-picks') {
      if (!url.searchParams.has('picks')) url.searchParams.set('picks','today');
    } else {
      url.searchParams.delete('picks');
    }
    if(!['daily-picks','long-term-investing'].includes(page))url.searchParams.set('page',page);
    else url.searchParams.delete('page');
    if (url.href!==window.location.href) window.history.pushState(window.history.state,'',url);
    setActivePage(page);
  };

  const renderPage = () => {
    switch (activePage) {
      case 'dashboard': return <Dashboard onNavigate={navigate} />;
      case 'research': return <Research />;
      case 'news': return <News />;
      case 'record': return <Record />;
      case 'review': return <Review />;
      case 'portfolio': return <Portfolio />;
      case 'long-term-investing': return <LongTermInvesting />;
      case 'screen': return <Screen />;
      case 'calibration': return <Calibration />;
      case 'quant-overview': return <QuantOverview onNavigate={navigate} />;
      case 'quant-backtest': return <QuantBacktest />;
      case 'quant-screen': return <QuantScreener />;
      case 'quant-stock': return <QuantStockCompare />;
      case 'paper-holdings': return <PaperHoldings />;
      case 'daily-picks': return <DailyPicks />;
      default: return <Dashboard onNavigate={navigate} />;
    }
  };

  return (
    <div style={{ display: 'flex' }}>
      <Sidebar activePage={activePage} onNavigate={navigate} />
      <main className="main-content">
        <ErrorBoundary key={activePage}>
          {renderPage()}
        </ErrorBoundary>
      </main>
    </div>
  );
}
