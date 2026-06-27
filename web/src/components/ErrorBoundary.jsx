import React from 'react';

export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  render() {
    if (this.state.error) {
      return (
        <div style={{ padding: 40, color: 'var(--down)' }}>
          <h2>页面崩溃</h2>
          <pre style={{ fontSize: 11, marginTop: 10, whiteSpace: 'pre-wrap' }}>
            {this.state.error.message}
          </pre>
          <button className="btn" style={{ marginTop: 16 }}
            onClick={() => this.setState({ error: null })}>
            重试
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
