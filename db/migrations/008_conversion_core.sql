-- Migration 008: conversion-core market intelligence and review workflow.
-- Runtime creation, compatibility columns, indexes, and legacy-stage migration
-- are handled by job_radar/storage.py; this file is a reference artifact.

CREATE TABLE IF NOT EXISTS market_jobs (job_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS job_sightings (
    sighting_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    run_id INTEGER NOT NULL,
    search_name TEXT NOT NULL,
    UNIQUE(job_id, run_id, search_name)
);
CREATE TABLE IF NOT EXISTS job_requirements (
    requirement_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    normalized_term TEXT NOT NULL,
    UNIQUE(job_id, normalized_term)
);
CREATE TABLE IF NOT EXISTS job_triage (job_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS application_packets (
    packet_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS application_packet_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    packet_id TEXT NOT NULL,
    normalized_term TEXT NOT NULL,
    UNIQUE(packet_id, normalized_term)
);
