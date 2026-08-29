import React, { useState } from 'react';
import Sidebar from './components/Sidebar';
import ErrorBoundary from './components/ErrorBoundary';
import Dashboard from './pages/Dashboard';
import Research from './pages/Research';
import Portfolio from './pages/Portfolio';
import Screen from './pages/Screen';
import News from './pages/News';
import Record from './pages/Record';
import Review from './pages/Review';
import Calibration from './pages/Calibration';
import QuantOverview from './pages/quant/QuantOverview';
import QuantBacktest from './pages/quant/QuantBacktest';
import QuantScreener from './pages/quant/QuantScreener';
import QuantStockCompare from './pages/quant/QuantStockCompare';

export default function App() {
  const [activePage, setActivePage] = useState('dashboard');

  const renderPage = () => {
    switch (activePage) {
      case 'dashboard': return <Dashboard onNavigate={setActivePage} />;
      case 'research': return <Research />;
      case 'news': return <News />;
      case 'record': return <Record />;
      case 'review': return <Review />;
      case 'portfolio': return <Portfolio />;
      case 'screen': return <Screen />;
      case 'calibration': return <Calibration />;
      case 'quant-overview': return <QuantOverview onNavigate={setActivePage} />;
      case 'quant-backtest': return <QuantBacktest />;
      case 'quant-screen': return <QuantScreener />;
      case 'quant-stock': return <QuantStockCompare />;
      default: return <Dashboard onNavigate={setActivePage} />;
    }
  };

  return (
    <div style={{ display: 'flex' }}>
      <Sidebar activePage={activePage} onNavigate={setActivePage} />
      <main className="main-content">
        <ErrorBoundary key={activePage}>
          {renderPage()}
        </ErrorBoundary>
      </main>
    </div>
  );
}
