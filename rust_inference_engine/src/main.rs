use atlas_inference_engine::config::RuntimeConfig;
use atlas_inference_engine::engine::InferenceEngine;
use atlas_inference_engine::server::build_router;
use std::io::{self, Write};
use std::sync::Arc;
use tokio::net::TcpListener;
use tracing_subscriber::EnvFilter;

/// Stdout writer that silently absorbs broken/closed pipe errors (e.g. when a parent
/// supervisor exits on Windows with ERROR_NO_DATA = 232) instead of panicking inside
/// request handler tasks and dropping live HTTP responses.
struct SafeStdout;

impl Write for SafeStdout {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        match io::stdout().write(buf) {
            Ok(n) => Ok(n),
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::BrokenPipe | io::ErrorKind::UnexpectedEof
                ) || e.raw_os_error() == Some(232) =>
            {
                Ok(buf.len())
            }
            Err(e) => Err(e),
        }
    }

    fn flush(&mut self) -> io::Result<()>{
        match io::stdout().flush() {
            Ok(()) => Ok(()),
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::BrokenPipe | io::ErrorKind::UnexpectedEof
                ) || e.raw_os_error() == Some(232) =>
            {
                Ok(())
            }
            Err(e) => Err(e),
        }
    }
}

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt()
        .with_writer(|| SafeStdout)
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .with_target(true)
        .init();

    let config = match RuntimeConfig::from_env() {
        Ok(cfg) => cfg,
        Err(err) => {
            tracing::error!("Configuration validation failed: {err}");
            std::process::exit(2);
        }
    };

    let bind_addr = config.bind_addr.clone();
    let engine = InferenceEngine::new(config);
    let app = build_router(Arc::clone(&engine));

    let listener = match TcpListener::bind(&bind_addr).await {
        Ok(l) => l,
        Err(err) => {
            tracing::error!("Failed to bind {bind_addr}: {err}");
            std::process::exit(1);
        }
    };

    tracing::info!(
        bind_addr = %bind_addr,
        contract_version = atlas_inference_engine::contracts::CONTRACT_VERSION,
        "Atlas Rust Inference Engine listening"
    );

    let shutdown_engine = Arc::clone(&engine);
    let server = axum::serve(listener, app).with_graceful_shutdown(async move {
        let _ = tokio::signal::ctrl_c().await;
        let cancelled = shutdown_engine
            .registry
            .cancel_all_active("service_shutdown");
        tracing::info!(cancelled_active = cancelled, "Graceful shutdown triggered");
    });

    if let Err(err) = server.await {
        tracing::error!("Server exited with error: {err}");
        std::process::exit(1);
    }
}
