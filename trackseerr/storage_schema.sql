CREATE TABLE artist_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                library_artist_id TEXT,
                discovery_id TEXT,
                mbid TEXT,
                name TEXT,
                confidence TEXT NOT NULL DEFAULT 'none' CHECK (confidence IN ('mbid', 'name', 'none')),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE custom_formats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                include_in_rename INTEGER NOT NULL DEFAULT 0,
                specifications_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE delay_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                order_idx INTEGER NOT NULL DEFAULT 0,
                preferred_protocol TEXT NOT NULL DEFAULT 'usenet',
                usenet_delay_min INTEGER NOT NULL DEFAULT 0,
                torrent_delay_min INTEGER NOT NULL DEFAULT 0,
                soulseek_delay_min INTEGER NOT NULL DEFAULT 0,
                bypass_if_highest_quality INTEGER NOT NULL DEFAULT 1,
                bypass_if_above_score INTEGER,
                tags_json TEXT NOT NULL DEFAULT '[]',
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE download_blocklist (
                id TEXT PRIMARY KEY,
                source_title TEXT NOT NULL,
                artist TEXT,
                album TEXT,
                release_guid TEXT,
                info_hash TEXT,
                protocol TEXT,
                indexer TEXT,
                reason TEXT,
                scope TEXT NOT NULL DEFAULT 'release',
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE download_clients (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                driver_type TEXT NOT NULL,
                host_url TEXT NOT NULL,
                api_key TEXT,
                username TEXT,
                password TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                priority INTEGER NOT NULL DEFAULT 1,
                extra_settings_json TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
CREATE TABLE download_history (
                id TEXT PRIMARY KEY,
                event TEXT NOT NULL,
                download_id TEXT,
                request_id TEXT,
                track_id TEXT,
                album_id TEXT,
                item_type TEXT,
                artist TEXT,
                album TEXT,
                title TEXT,
                release_title TEXT,
                quality TEXT,
                indexer TEXT,
                protocol TEXT,
                client TEXT,
                info_hash TEXT,
                release_guid TEXT,
                message TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , "trigger" TEXT, "trigger_ref" TEXT, "trigger_label" TEXT);
CREATE TABLE general_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                application_url TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            , api_key TEXT NOT NULL DEFAULT '', lastfm_api_key TEXT NOT NULL DEFAULT '', lastfm_api_secret TEXT NOT NULL DEFAULT '', plex_webhook_secret TEXT NOT NULL DEFAULT '', plex_history_poll_minutes INTEGER NOT NULL DEFAULT 15, require_mfa_local INTEGER NOT NULL DEFAULT 0, default_quota_tracks INTEGER NOT NULL DEFAULT 25, default_quota_albums INTEGER NOT NULL DEFAULT 10, default_quota_discographies INTEGER NOT NULL DEFAULT 1, default_quota_window_days INTEGER NOT NULL DEFAULT 7, default_user_permissions INTEGER NOT NULL DEFAULT 34, last_role TEXT NOT NULL DEFAULT '', instance_id TEXT NOT NULL DEFAULT '', role_change_notice TEXT NOT NULL DEFAULT '', vapid_public_key TEXT, vapid_private_key TEXT, vapid_sub TEXT, update_check_enabled INTEGER NOT NULL DEFAULT 1, update_latest_version TEXT, update_release_url TEXT, update_published_at TEXT, update_checked_at TEXT, update_error TEXT, display_timezone TEXT NOT NULL DEFAULT '');
CREATE TABLE import_lists (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                provider TEXT NOT NULL,
                config_json TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1,
                monitor_mode TEXT NOT NULL DEFAULT 'track',
                artist_monitor_option TEXT,
                quality_profile_id TEXT,
                sync_interval_minutes INTEGER NOT NULL DEFAULT 1440,
                last_synced_at TEXT,
                last_status TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , tags_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE indexers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                indexer_type TEXT NOT NULL,
                host_url TEXT NOT NULL,
                api_key TEXT,
                categories TEXT NOT NULL DEFAULT '3000,3010,3020,3030,3040',
                enabled INTEGER NOT NULL DEFAULT 1,
                priority INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            , seed_ratio REAL, seed_time_minutes INTEGER, discography_seed_time_minutes INTEGER, minimum_seeders INTEGER, pack_scan TEXT NOT NULL DEFAULT 'off');
CREATE TABLE internal_nonces (nonce TEXT PRIMARY KEY, seen_at INTEGER NOT NULL);
CREATE TABLE item_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event TEXT NOT NULL,
                artist_id TEXT,
                album_id TEXT,
                track_id TEXT,
                artist_name TEXT NOT NULL DEFAULT '',
                album_title TEXT NOT NULL DEFAULT '',
                track_title TEXT NOT NULL DEFAULT '',
                "trigger" TEXT,
                trigger_ref TEXT,
                trigger_label TEXT,
                actor_user_id TEXT,
                request_id TEXT,
                download_id TEXT,
                message TEXT NOT NULL DEFAULT '',
                details_json TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE kv_store (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP));
CREATE TABLE library_collections (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                clean_name TEXT NOT NULL,
                summary TEXT,
                poster_url TEXT,
                monitored INTEGER NOT NULL DEFAULT 1,
                foreign_id TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE library_health_dismissals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL CHECK (scope IN ('file', 'folder')),
                path TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE (scope, path)
            );
CREATE TABLE "library_health_findings" (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('server_unindexed', 'server_stale', 'weak_match', 'orphan_torrent', 'cleanup_failed', 'long_name', 'edition_mismatch')),
                server_kind TEXT,
                cause TEXT NOT NULL,
                group_key TEXT NOT NULL,
                path TEXT NOT NULL,
                detail_json TEXT,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                dismissed INTEGER NOT NULL DEFAULT 0,
                UNIQUE (kind, path)
            );
CREATE TABLE library_health_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                server_kind TEXT,
                disk_files INTEGER NOT NULL DEFAULT 0,
                server_files INTEGER NOT NULL DEFAULT 0,
                unindexed INTEGER NOT NULL DEFAULT 0,
                stale INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                server_counts TEXT
            );
CREATE TABLE lidarr_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                url TEXT,
                api_key TEXT,
                auto_search INTEGER NOT NULL DEFAULT 1,
                root_folder TEXT,
                quality_profile_id INTEGER,
                metadata_profile_id INTEGER,
                trickle_rate_seconds REAL NOT NULL DEFAULT 3.0,
                trickle_batch_size INTEGER NOT NULL DEFAULT 25,
                auto_trickle INTEGER NOT NULL DEFAULT 0,
                auto_trickle_interval_minutes INTEGER NOT NULL DEFAULT 30,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            , monitor_option TEXT NOT NULL DEFAULT 'all', tag_ids TEXT NOT NULL DEFAULT '[]', prefer_singles INTEGER NOT NULL DEFAULT 1);
CREATE TABLE listenbrainz_history_state (
                user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                newest_ts INTEGER,
                oldest_ts INTEGER,
                backfill_done INTEGER NOT NULL DEFAULT 0,
                last_run_at TEXT,
                last_error TEXT,
                imported_total INTEGER NOT NULL DEFAULT 0
            );
CREATE TABLE login_attempts (key TEXT NOT NULL, attempted_at INTEGER NOT NULL);
CREATE TABLE mb_id_redirects (
                old_id TEXT PRIMARY KEY,
                new_id TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                seen_at TEXT NOT NULL
            );
CREATE TABLE mb_metadata_cache (
                cache_key TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );
CREATE TABLE media_management_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                artist_folder_format TEXT NOT NULL DEFAULT '{Artist Name}',
                album_folder_format TEXT NOT NULL DEFAULT '{Album Title} ({Release Year}){[ - Album Type]}',
                standard_track_format TEXT NOT NULL DEFAULT '{Album Title}{ - [{Album Type}]}{ (Release Year)}/{track:00} - {Track Title}',
                compilation_track_format TEXT NOT NULL DEFAULT '{track:00} - {Track ArtistName} - {Track Title}',
                multi_disc_folder_format TEXT NOT NULL DEFAULT '{Medium Format} {medium:00}',
                root_folder_path TEXT NOT NULL DEFAULT '/data/media/music',
                colon_replacement_format TEXT NOT NULL DEFAULT ' - ',
                replace_illegal_characters INTEGER NOT NULL DEFAULT 1,
                rename_artist_folders INTEGER NOT NULL DEFAULT 0,
                allow_multiple_editions INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            , staging_folder_path TEXT NOT NULL DEFAULT '', import_mode TEXT NOT NULL DEFAULT 'move', write_audio_tags INTEGER NOT NULL DEFAULT 1, embed_artwork INTEGER NOT NULL DEFAULT 1, save_cover_art_file INTEGER NOT NULL DEFAULT 1, delete_completed_transfers INTEGER NOT NULL DEFAULT 0, enable_quality_upgrades INTEGER NOT NULL DEFAULT 1, library_mode TEXT NOT NULL DEFAULT 'native', seed_ratio_limit REAL, seed_time_limit_minutes INTEGER, enrich_mbids INTEGER NOT NULL DEFAULT 1, acoustid_api_key TEXT, mb_mirror_url TEXT NOT NULL DEFAULT 'https://api.brainzmash.cc', prefer_local_artwork INTEGER NOT NULL DEFAULT 1, scan_monitor_option TEXT NOT NULL DEFAULT 'existing', add_monitor_option TEXT NOT NULL DEFAULT 'all', add_metadata_profile_id INTEGER, import_bitrate_check TEXT NOT NULL DEFAULT 'warn', import_fingerprint TEXT NOT NULL DEFAULT 'all', import_link_musicbrainz INTEGER NOT NULL DEFAULT 1, keep_compilations_together INTEGER NOT NULL DEFAULT 0, compilation_album_artist TEXT NOT NULL DEFAULT 'various', torrent_hardlink_tags TEXT NOT NULL DEFAULT 'copy_and_tag', seed_complete_action TEXT NOT NULL DEFAULT 'remove', recycle_bin_path TEXT NOT NULL DEFAULT '', recycle_bin_cleanup_days INTEGER NOT NULL DEFAULT 30, recycle_bin_permanent_delete INTEGER NOT NULL DEFAULT 0, quarantine_folder_path TEXT NOT NULL DEFAULT '', multi_disc_track_format TEXT NOT NULL DEFAULT '{Album Title}{ - [{Album Type}]}{ (Release Year)}/Disc {medium:00}/{track:00} - {Track Title}', acoustid_user_key TEXT, remix_credit TEXT NOT NULL DEFAULT 'original', featured_artists TEXT NOT NULL DEFAULT 'in_title', compilation_artist_folder TEXT NOT NULL DEFAULT 'Various Artists', inbox_folder_path TEXT NOT NULL DEFAULT '', inbox_auto_import INTEGER NOT NULL DEFAULT 1, ticketmaster_api_key TEXT, seatgeek_client_id TEXT, edmtrain_api_key TEXT, tag_date_source TEXT NOT NULL DEFAULT 'original', id3_version TEXT NOT NULL DEFAULT '2.4', tag_genre TEXT NOT NULL DEFAULT 'off', tag_sort_names INTEGER NOT NULL DEFAULT 0, tag_featured_artists TEXT NOT NULL DEFAULT 'same_as_files', self_heal_retag INTEGER NOT NULL DEFAULT 1, deezer_fallback_enabled INTEGER NOT NULL DEFAULT 1, itunes_fallback_enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE media_server_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                type TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                password TEXT NOT NULL DEFAULT '',
                api_key TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            , credentials_type TEXT NOT NULL DEFAULT '', path_mapping_json TEXT NOT NULL DEFAULT '', plex_account_token TEXT NOT NULL DEFAULT '', plex_account_username TEXT NOT NULL DEFAULT '');
CREATE TABLE media_servers (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('plex', 'subsonic', 'jellyfin')),
                source TEXT NOT NULL DEFAULT 'settings' CHECK (source IN ('settings', 'env')),
                name TEXT NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                password TEXT NOT NULL DEFAULT '',
                api_key TEXT NOT NULL DEFAULT '',
                credentials_type TEXT NOT NULL DEFAULT '',
                music_section TEXT NOT NULL DEFAULT '',
                verify_ssl INTEGER NOT NULL DEFAULT 1,
                enabled INTEGER NOT NULL DEFAULT 1,
                use_refresh INTEGER NOT NULL DEFAULT 1,
                use_playlists INTEGER NOT NULL DEFAULT 1,
                use_users INTEGER NOT NULL DEFAULT 1,
                use_scrobbles INTEGER NOT NULL DEFAULT 1,
                use_ratings INTEGER NOT NULL DEFAULT 0,
                use_rating_issues INTEGER NOT NULL DEFAULT 0,
                rating_issue_max_stars INTEGER NOT NULL DEFAULT 1,
                rating_issue_existing INTEGER NOT NULL DEFAULT 1,
                rating_issue_clear_on_fix INTEGER NOT NULL DEFAULT 1,
                rating_issue_albums INTEGER NOT NULL DEFAULT 0,
                is_login INTEGER NOT NULL DEFAULT 0,
                path_mapping_json TEXT NOT NULL DEFAULT '',
                link_url TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE media_rating_flags (
                server_id TEXT NOT NULL,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                item_id TEXT NOT NULL,
                stars REAL NOT NULL,
                track_id TEXT,
                issue_id TEXT,
                clear_requested INTEGER NOT NULL DEFAULT 0,
                first_seen_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (server_id, user_id, item_id)
            );
CREATE TABLE media_rating_sweeps (
                server_id TEXT NOT NULL,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                seeded_at TEXT NOT NULL,
                last_swept_at TEXT NOT NULL,
                PRIMARY KEY (server_id, user_id)
            );
CREATE TABLE "native_metadata_profiles" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                primary_types TEXT NOT NULL,
                secondary_types TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE notification_channels (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                channel_type TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                config_json TEXT NOT NULL DEFAULT '{}',
                events_json TEXT NOT NULL DEFAULT '["request_created","request_approved","request_rejected","download_started","item_available","download_failed"]',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            , owner_user_id TEXT);
CREATE TABLE pending_releases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_key TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                artist_name TEXT NOT NULL DEFAULT '',
                album TEXT,
                item_type TEXT NOT NULL DEFAULT 'track',
                album_id TEXT,
                track_id TEXT,
                request_id TEXT,
                protocol TEXT NOT NULL DEFAULT '',
                quality TEXT,
                format_score INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL DEFAULT '{}',
                rank_json TEXT NOT NULL DEFAULT '[]',
                delay_profile_id INTEGER,
                reason TEXT NOT NULL DEFAULT '',
                added_at TEXT NOT NULL,
                release_at TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT);
CREATE TABLE delay_windows_served (
                item_key TEXT NOT NULL,
                protocol TEXT NOT NULL,
                album_id TEXT,
                track_id TEXT,
                request_id TEXT,
                served_at TEXT NOT NULL,
                PRIMARY KEY (item_key, protocol)
            );
CREATE INDEX idx_delay_served_served_at ON delay_windows_served(served_at);
CREATE TABLE quality_definitions (
                quality TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                min_kbps REAL,
                preferred_kbps REAL,
                max_kbps REAL,
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE quality_profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                cutoff TEXT NOT NULL,
                items_json TEXT NOT NULL,
                preferred_tags_json TEXT NOT NULL DEFAULT '[]',
                ignored_tags_json TEXT NOT NULL DEFAULT '[]',
                min_size_mb REAL,
                max_size_mb REAL,
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            , custom_formats_json TEXT, min_score INTEGER, upgrade_allowed INTEGER NOT NULL DEFAULT 1, format_items_json TEXT NOT NULL DEFAULT '[]', min_format_score INTEGER NOT NULL DEFAULT 0, cutoff_format_score INTEGER NOT NULL DEFAULT 0, min_upgrade_format_score INTEGER NOT NULL DEFAULT 1);
CREATE TABLE release_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                enabled INTEGER NOT NULL DEFAULT 1,
                required_json TEXT NOT NULL DEFAULT '[]',
                ignored_json TEXT NOT NULL DEFAULT '[]',
                indexer_ids_json TEXT NOT NULL DEFAULT '[]',
                tags_json TEXT NOT NULL DEFAULT '[]',
                quality_profile_ids_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
                );
CREATE TABLE scrobble_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE system_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                source TEXT NOT NULL,
                message TEXT NOT NULL,
                details_json TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL UNIQUE COLLATE NOCASE,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE task_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                trigger TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                message TEXT,
                duration_ms INTEGER
            );
CREATE TABLE user_notification_prefs (
                user_id TEXT NOT NULL,
                event TEXT NOT NULL,
                in_app INTEGER NOT NULL DEFAULT 1,
                push INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (user_id, event)
            );
CREATE TABLE user_notifications (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                event TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                link TEXT,
                created_at TEXT NOT NULL,
                read_at TEXT
            );
CREATE TABLE user_tombstones (
                user_id TEXT PRIMARY KEY,
                deleted_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                deleted_by TEXT
            );
CREATE TABLE users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                email TEXT,
                is_admin INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , permissions INTEGER NOT NULL DEFAULT 34, request_limit_quota INTEGER, request_limit_days INTEGER DEFAULT 7, auth_type TEXT NOT NULL DEFAULT 'plex', password_hash TEXT, password_changed_at TEXT, disabled INTEGER NOT NULL DEFAULT 0, sessions_revoked_at TEXT, last_login_at TEXT, totp_secret TEXT, totp_last_counter INTEGER, failed_logins INTEGER NOT NULL DEFAULT 0, locked_until TEXT, quota_tracks INTEGER, quota_albums INTEGER, quota_discographies INTEGER, quota_window_days INTEGER, last_seen_changelog_version TEXT, onboarding_done_at TEXT, share_favorite_ratings INTEGER NOT NULL DEFAULT 0);
CREATE TABLE web_push_subscriptions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                endpoint TEXT NOT NULL UNIQUE,
                p256dh TEXT NOT NULL,
                auth TEXT NOT NULL,
                user_agent TEXT,
                created_at TEXT NOT NULL,
                last_success_at TEXT,
                failure_count INTEGER NOT NULL DEFAULT 0
            );
CREATE TABLE import_list_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                list_id TEXT NOT NULL REFERENCES import_lists(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                external_key TEXT NOT NULL,
                mbid TEXT,
                artist_mbid TEXT,
                artist_name TEXT NOT NULL DEFAULT '',
                album_title TEXT NOT NULL DEFAULT '',
                track_title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                applied_level TEXT,
                error TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT,
                artist_added_by_item INTEGER NOT NULL DEFAULT 0,
                first_seen_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                last_seen_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE (list_id, kind, external_key)
            );
CREATE TABLE library_artists (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                clean_name TEXT NOT NULL,
                foreign_artist_id TEXT,
                path TEXT,
                monitored INTEGER NOT NULL DEFAULT 1,
                quality_profile_id TEXT REFERENCES quality_profiles(id),
                metadata_json TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , mbid TEXT, image_url TEXT, banner_url TEXT, bio TEXT, genres TEXT, country TEXT, monitor_option TEXT NOT NULL DEFAULT 'all', sort_name TEXT NOT NULL DEFAULT '', search_text TEXT NOT NULL DEFAULT '', search_clean TEXT NOT NULL DEFAULT '', metadata_profile_id INTEGER REFERENCES "native_metadata_profiles"(id) ON DELETE SET NULL, pending_profile_recompute INTEGER NOT NULL DEFAULT 0, art_version TEXT, artist_type TEXT, member_count INTEGER, begin_year INTEGER, end_year INTEGER, popularity INTEGER, fame INTEGER, art_last_served_at TEXT);
CREATE TABLE lastfm_auth_states (
                state TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                forward_url TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE match_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_title TEXT NOT NULL,
                source_artist TEXT NOT NULL,
                plex_rating_key TEXT NOT NULL,
                plex_title TEXT NOT NULL,
                plex_artist TEXT NOT NULL,
                created_by TEXT REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE(source_title, source_artist)
            );
CREATE TABLE IF NOT EXISTS server_match_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                source_title TEXT NOT NULL,
                source_artist TEXT NOT NULL,
                item_id TEXT NOT NULL,
                item_title TEXT NOT NULL,
                item_artist TEXT NOT NULL,
                created_by TEXT REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE (server_id, source_title, source_artist)
            );
CREATE TABLE IF NOT EXISTS library_match_pins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_title TEXT NOT NULL,
                source_artist TEXT NOT NULL,
                track_id TEXT NOT NULL REFERENCES library_tracks(id) ON DELETE CASCADE,
                created_by TEXT REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE (source_title, source_artist)
            );
CREATE TABLE track_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_title TEXT NOT NULL,
                source_artist TEXT NOT NULL,
                source_key TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL CHECK (kind IN ('alias','ignore')),
                status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')),
                target_title TEXT,
                target_artist TEXT,
                target_album TEXT,
                discovery_id TEXT,
                playlist_id TEXT,
                issue_id TEXT,
                suggested_by TEXT REFERENCES users(id) ON DELETE SET NULL,
                decided_by TEXT REFERENCES users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                decided_at TEXT
            );
CREATE TABLE music_requests (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                item_type TEXT NOT NULL,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                album TEXT,
                cover_url TEXT,
                preview_url TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                release_date TEXT,
                foreign_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, quality_profile_id TEXT REFERENCES quality_profiles(id), current_quality TEXT, cutoff_met INTEGER NOT NULL DEFAULT 1, batch_id TEXT, batch_kind TEXT, status_reason TEXT, status_message TEXT, "trigger" TEXT, "trigger_ref" TEXT, "trigger_label" TEXT, retry_attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT, catalog_track_id TEXT, catalog_album_id TEXT, catalog_seeded_at TEXT, catalog_seed_status TEXT,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
CREATE TABLE playlists (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                service TEXT NOT NULL DEFAULT 'spotify',
                description TEXT NOT NULL DEFAULT '',
                poster_url TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                last_synced_at TEXT,
                sync_status TEXT NOT NULL DEFAULT 'never_synced',
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , creator_id TEXT REFERENCES users(id), tracks_json TEXT, monitor_mode TEXT NOT NULL DEFAULT 'track', source_kind TEXT, source_ref TEXT, auto_request INTEGER NOT NULL DEFAULT 0, sync_fingerprint TEXT);
CREATE TABLE plex_mix_snapshots (
                id TEXT PRIMARY KEY,
                plex_user TEXT NOT NULL,
                mix_key TEXT NOT NULL,
                mix_title TEXT NOT NULL,
                playlist_title TEXT NOT NULL,
                rating_key TEXT,
                auto_refresh INTEGER NOT NULL DEFAULT 0,
                last_refreshed_at TEXT,
                created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
                UNIQUE (plex_user, mix_key)
            );
CREATE TABLE sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
                data TEXT NOT NULL DEFAULT '{}',
                expires_at TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE tailored_mix_configs (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                mix_type TEXT NOT NULL,
                name TEXT NOT NULL,
                seed_artist TEXT,
                track_count INTEGER NOT NULL DEFAULT 30,
                discovery_ratio REAL NOT NULL DEFAULT 0.7,
                seed_window_days INTEGER NOT NULL DEFAULT 14,
                excluded_genres_json TEXT NOT NULL DEFAULT '[]',
                included_genres_json TEXT NOT NULL DEFAULT '[]',
                auto_acquire_missing INTEGER NOT NULL DEFAULT 0,
                max_weekly_acquisitions INTEGER NOT NULL DEFAULT 10,
                quality_profile_id TEXT REFERENCES quality_profiles(id) ON DELETE SET NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_generated_at TEXT,
                last_result_json TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE user_invites (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                purpose TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used_at TEXT,
                created_by TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE user_listens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                artist TEXT NOT NULL,
                title TEXT NOT NULL,
                album TEXT,
                rating_key TEXT,
                duration_ms INTEGER,
                played_at TEXT NOT NULL,
                source TEXT NOT NULL,
                lastfm_status TEXT NOT NULL DEFAULT 'skipped',
                listenbrainz_status TEXT NOT NULL DEFAULT 'skipped',
                forward_attempts INTEGER NOT NULL DEFAULT 0,
                last_forward_error TEXT
            );
CREATE TABLE user_recovery_codes (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                code_hash TEXT NOT NULL,
                used_at TEXT,
                PRIMARY KEY (user_id, code_hash)
            );
CREATE TABLE user_scrobble_configs (
                user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                scrobbling_enabled INTEGER NOT NULL DEFAULT 1,
                lastfm_username TEXT,
                lastfm_session_key TEXT,
                listenbrainz_token TEXT,
                listenbrainz_username TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , listenbrainz_import_enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE artist_tags (
                artist_id TEXT NOT NULL REFERENCES library_artists(id) ON DELETE CASCADE,
                tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
                PRIMARY KEY (artist_id, tag_id)
            );
CREATE TABLE library_albums (
                id TEXT PRIMARY KEY,
                artist_id TEXT NOT NULL REFERENCES library_artists(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                clean_title TEXT NOT NULL,
                foreign_album_id TEXT,
                release_date TEXT,
                year INTEGER,
                album_type TEXT NOT NULL DEFAULT 'album',
                monitored INTEGER NOT NULL DEFAULT 1,
                path TEXT,
                cover_url TEXT,
                total_tracks INTEGER,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , mb_release_group_id TEXT, mb_release_id TEXT, genres TEXT, sort_title TEXT NOT NULL DEFAULT '', search_text TEXT NOT NULL DEFAULT '', search_clean TEXT NOT NULL DEFAULT '', secondary_types TEXT, art_version TEXT, monitored_by_hand INTEGER NOT NULL DEFAULT 0, compilation_artist TEXT, collecting_since TEXT, physical_plan TEXT, edition_pinned INTEGER NOT NULL DEFAULT 0, art_last_served_at TEXT);
CREATE TABLE media_issues (
                id TEXT PRIMARY KEY,
                request_id TEXT REFERENCES music_requests(id) ON DELETE SET NULL,
                media_title TEXT NOT NULL,
                artist TEXT NOT NULL,
                issue_type TEXT NOT NULL,
                problem_details TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            , resolved_at TEXT, resolved_by TEXT, album_id TEXT, track_id TEXT, discovery_id TEXT, item_type TEXT, reporter_seen_at TEXT, last_activity_at TEXT, last_staff_activity_at TEXT);
CREATE TABLE missing_tracks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                album TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , lidarr_status TEXT NOT NULL DEFAULT 'unmonitored', list_applied_at TEXT, artist_added_by_item INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT);
CREATE TABLE playlist_targets (
                playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (playlist_id, user_id)
            );
CREATE TABLE playlist_server_excludes (
                playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                PRIMARY KEY (playlist_id, server_id)
            );
CREATE TABLE playlist_server_state (
                playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                matched INTEGER NOT NULL DEFAULT 0,
                missing INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '',
                synced_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (playlist_id, server_id)
            );
CREATE TABLE user_server_accounts (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                secret_sealed TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (user_id, server_id)
            );
CREATE TABLE server_user_links (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                server_user_id TEXT NOT NULL,
                server_username TEXT NOT NULL,
                source TEXT NOT NULL CHECK (source IN ('imported', 'manual')),
                PRIMARY KEY (user_id, server_id)
            );
CREATE INDEX idx_server_user_links_server ON server_user_links(server_id, server_user_id);
CREATE TABLE server_playlist_ids (
                playlist_id TEXT NOT NULL,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                server_playlist_id TEXT NOT NULL,
                PRIMARY KEY (playlist_id, server_id, user_id)
            );
CREATE TABLE server_playlist_sources (
                playlist_id TEXT PRIMARY KEY REFERENCES playlists(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                server_playlist_id TEXT NOT NULL,
                server_user TEXT NOT NULL DEFAULT ''
            );
CREATE TABLE plex_playlist_registry (
                plex_user TEXT NOT NULL,
                rating_key TEXT NOT NULL,
                title TEXT NOT NULL,
                kind TEXT NOT NULL,
                owner TEXT NOT NULL,
                ignored INTEGER NOT NULL DEFAULT 0,
                trackseerr_playlist_id TEXT REFERENCES playlists(id) ON DELETE SET NULL,
                last_seen_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (plex_user, rating_key)
            );
CREATE TABLE mix_acquisitions (
                mix_id TEXT NOT NULL REFERENCES tailored_mix_configs(id) ON DELETE CASCADE,
                request_id TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (mix_id, request_id)
            );
CREATE TABLE library_collection_albums (
                collection_id TEXT NOT NULL REFERENCES library_collections(id) ON DELETE CASCADE,
                album_id TEXT NOT NULL REFERENCES library_albums(id) ON DELETE CASCADE,
                order_index INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (collection_id, album_id)
            );
CREATE TABLE library_tracks (
                id TEXT PRIMARY KEY,
                album_id TEXT NOT NULL REFERENCES library_albums(id) ON DELETE CASCADE,
                artist_id TEXT NOT NULL REFERENCES library_artists(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                clean_title TEXT NOT NULL,
                track_number INTEGER NOT NULL DEFAULT 1,
                disc_number INTEGER NOT NULL DEFAULT 1,
                duration_seconds REAL,
                monitored INTEGER NOT NULL DEFAULT 1,
                foreign_track_id TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , mb_recording_id TEXT, isrc TEXT, last_searched_at TEXT, sort_title TEXT NOT NULL DEFAULT '', search_text TEXT NOT NULL DEFAULT '', search_clean TEXT NOT NULL DEFAULT '', has_file INTEGER NOT NULL DEFAULT 0, max_size_bytes INTEGER, artist_sort TEXT NOT NULL DEFAULT '', album_sort TEXT NOT NULL DEFAULT '', album_date TEXT);
CREATE TABLE issue_comments (
                id TEXT PRIMARY KEY,
                issue_id TEXT NOT NULL REFERENCES media_issues(id) ON DELETE CASCADE,
                user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                is_system INTEGER NOT NULL DEFAULT 0
            );
CREATE TABLE active_downloads (
                id TEXT PRIMARY KEY,
                request_id TEXT,
                client_id TEXT NOT NULL,
                download_hash TEXT,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                item_type TEXT NOT NULL DEFAULT 'track',
                status TEXT NOT NULL DEFAULT 'queued',
                progress REAL NOT NULL DEFAULT 0.0,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                source_path TEXT,
                target_path TEXT,
                error_message TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, track_id TEXT REFERENCES library_tracks(id), album_id TEXT REFERENCES library_albums(id), progress_updated_at TEXT, indexer TEXT, quality TEXT, protocol TEXT, unmatched_files TEXT, indexer_id TEXT, seed_ratio_target REAL, seed_time_target_minutes INTEGER, seed_rule_source TEXT, seed_ratio_current REAL, seeding_seconds INTEGER, cleanup_attempts INTEGER NOT NULL DEFAULT 0, cleanup_error TEXT, placed_files TEXT, remote_state TEXT, hidden_from_queue INTEGER NOT NULL DEFAULT 0, selected_files TEXT,
                FOREIGN KEY (client_id) REFERENCES download_clients(id) ON DELETE CASCADE,
                FOREIGN KEY (request_id) REFERENCES music_requests(id) ON DELETE SET NULL
            );
CREATE TABLE library_track_artists (
                track_id TEXT NOT NULL REFERENCES library_tracks(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                artist_name TEXT NOT NULL,
                artist_mbid TEXT,
                role TEXT NOT NULL CHECK (role IN ('primary','featured','remixer')),
                join_phrase TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL CHECK (source IN ('musicbrainz','tags','title')),
                PRIMARY KEY (track_id, position)
            );
CREATE TABLE library_files (
                id TEXT PRIMARY KEY,
                track_id TEXT NOT NULL REFERENCES library_tracks(id) ON DELETE CASCADE,
                file_path TEXT NOT NULL UNIQUE,
                relative_path TEXT NOT NULL,
                codec TEXT NOT NULL,
                bitrate INTEGER,
                sample_rate INTEGER,
                bits_per_sample INTEGER,
                quality_name TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                cutoff_met INTEGER NOT NULL DEFAULT 1,
                date_added TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            , source TEXT, source_store TEXT);
CREATE TABLE album_physical_copies (album_id TEXT NOT NULL REFERENCES library_albums(id) ON DELETE CASCADE, format TEXT NOT NULL CHECK (format IN ('cd','vinyl','cassette','other')), added_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), PRIMARY KEY (album_id, format));
CREATE INDEX idx_album_physical_format ON album_physical_copies(format);
CREATE TABLE user_concert_locations (user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, label TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL, country_code TEXT, radius_km INTEGER NOT NULL DEFAULT 80, updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP));
CREATE TABLE concert_events (id TEXT PRIMARY KEY, provider TEXT NOT NULL, provider_event_id TEXT NOT NULL, name TEXT NOT NULL, starts_at TEXT, local_date TEXT NOT NULL, venue_name TEXT, city TEXT, region TEXT, country_code TEXT, latitude REAL, longitude REAL, ticket_url TEXT, image_url TEXT, performers_json TEXT NOT NULL DEFAULT '[]', fetched_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), UNIQUE (provider, provider_event_id));
CREATE INDEX idx_concert_events_date ON concert_events(local_date);
CREATE INDEX idx_concert_events_geo ON concert_events(latitude, longitude);
CREATE TABLE concert_event_artists (event_id TEXT NOT NULL REFERENCES concert_events(id) ON DELETE CASCADE, artist_id TEXT NOT NULL REFERENCES library_artists(id) ON DELETE CASCADE, performer_name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'headliner' CHECK (role IN ('headliner','support')), PRIMARY KEY (event_id, artist_id));
CREATE INDEX idx_concert_event_artists_artist ON concert_event_artists(artist_id);
CREATE TABLE user_saved_shows (user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, event_id TEXT NOT NULL REFERENCES concert_events(id) ON DELETE CASCADE, saved_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), PRIMARY KEY (user_id, event_id));
CREATE TABLE user_calendar_feeds (user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP));
CREATE TABLE user_favorite_artists (user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, artist_name TEXT NOT NULL, clean_name TEXT NOT NULL, deezer_id TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL, rating INTEGER NOT NULL DEFAULT 5 CHECK (rating BETWEEN 1 AND 5), created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), PRIMARY KEY (user_id, clean_name));
CREATE TABLE user_discovery_feedback (user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, kind TEXT NOT NULL CHECK (kind IN ('like_genre','hide_genre','more_artist','hide_artist')), target_key TEXT NOT NULL, display_name TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), PRIMARY KEY (user_id, kind, target_key));
CREATE TABLE user_gem_events (user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, artist_key TEXT NOT NULL, event TEXT NOT NULL CHECK (event IN ('shown','opened','requested','more','hidden','played')), created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP));
CREATE INDEX idx_user_gem_events_user_artist ON user_gem_events(user_id, artist_key);
CREATE INDEX idx_user_gem_events_created ON user_gem_events(created_at);
CREATE TABLE user_discover_events (user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, row_key TEXT NOT NULL, artist_key TEXT NOT NULL, event TEXT NOT NULL CHECK (event IN ('shown','opened','requested','more','hidden')), created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP));
CREATE INDEX idx_user_discover_events_user_artist ON user_discover_events(user_id, artist_key);
CREATE INDEX idx_user_discover_events_created ON user_discover_events(created_at);
CREATE INDEX idx_playlist_targets_user ON playlist_targets(user_id);
CREATE INDEX idx_missing_tracks_playlist ON missing_tracks(playlist_id);
CREATE INDEX idx_sessions_user ON sessions(user_id);
CREATE INDEX idx_match_overrides_lookup ON match_overrides(source_title, source_artist);
CREATE INDEX idx_track_aliases_status ON track_aliases(status);
CREATE INDEX idx_missing_tracks_lidarr_status ON missing_tracks(lidarr_status);
CREATE INDEX idx_requests_user ON music_requests(user_id);
CREATE INDEX idx_requests_status ON music_requests(status);
CREATE TABLE search_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                source_name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                query_artist TEXT,
                query_title TEXT,
                query_album TEXT,
                rung INTEGER NOT NULL DEFAULT 1,
                result_count INTEGER NOT NULL DEFAULT 0,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                trigger_kind TEXT,
                trigger_ref TEXT,
                trigger_label TEXT,
                request_id TEXT,
                track_id TEXT,
                album_id TEXT
            );
CREATE INDEX idx_search_log_created ON search_log(created_at);
CREATE INDEX idx_search_log_source_type ON search_log(source_type);
CREATE INDEX idx_search_log_album_created ON search_log(album_id, created_at);
CREATE INDEX idx_active_downloads_status ON active_downloads(status);
CREATE INDEX idx_active_downloads_client ON active_downloads(client_id);
CREATE INDEX idx_notification_channels_enabled ON notification_channels(enabled);
CREATE INDEX idx_media_issues_status ON media_issues(status);
CREATE INDEX idx_media_issues_user ON media_issues(user_id);
CREATE INDEX idx_music_requests_cutoff ON music_requests(status, cutoff_met);
CREATE INDEX idx_lib_artists_clean_name ON library_artists(clean_name);
CREATE INDEX idx_lib_artists_foreign ON library_artists(foreign_artist_id);
CREATE INDEX idx_lib_albums_artist ON library_albums(artist_id);
CREATE INDEX idx_lib_albums_clean_title ON library_albums(clean_title);
CREATE INDEX idx_lib_albums_foreign ON library_albums(foreign_album_id);
CREATE INDEX idx_lib_tracks_album ON library_tracks(album_id);
CREATE INDEX idx_lib_tracks_artist ON library_tracks(artist_id);
CREATE INDEX idx_lib_tracks_clean_title ON library_tracks(clean_title);
CREATE INDEX idx_lib_tracks_foreign ON library_tracks(foreign_track_id);
CREATE INDEX idx_lib_track_artists_mbid ON library_track_artists(artist_mbid);
CREATE INDEX idx_lib_track_artists_name ON library_track_artists(lower(artist_name));
CREATE INDEX idx_lib_files_track ON library_files(track_id);
CREATE INDEX idx_lib_files_path ON library_files(file_path);
CREATE INDEX idx_lib_files_cutoff ON library_files(cutoff_met);

CREATE TABLE file_fingerprints (
    file_id TEXT PRIMARY KEY REFERENCES library_files(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    duration REAL,
    fingerprint TEXT,
    status TEXT NOT NULL,          -- 'ok' | 'no_result' | 'error'
    matches_json TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    looked_up_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
);

CREATE TABLE acoustid_submissions (
    file_id TEXT PRIMARY KEY REFERENCES library_files(id) ON DELETE CASCADE,
    recording_mbid TEXT NOT NULL,
    fingerprint_hash TEXT NOT NULL,
    submission_id INTEGER,
    status TEXT NOT NULL,
    reason TEXT,
    submitted_at TEXT,
    checked_at TEXT
);
CREATE INDEX idx_acoustid_submissions_status ON acoustid_submissions(status);

CREATE TABLE slskd_challenges (
    id TEXT PRIMARY KEY,                 -- "chal-" + uuid4 hex[:12]
    client_id TEXT NOT NULL,
    username TEXT NOT NULL,              -- sharer's Soulseek name as slskd reports it
    message_id TEXT NOT NULL,            -- slskd message id (str)
    message TEXT NOT NULL,
    download_id TEXT,                    -- active_downloads.id it blocked, if linked
    download_title TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','replied','dismissed','expired')),
    received_at TEXT NOT NULL,           -- ISO-8601 UTC
    expires_at TEXT,                     -- ISO-8601 UTC, NULL = unknown
    replied_at TEXT,
    reply_text TEXT,
    surfaced INTEGER NOT NULL DEFAULT 1,
    UNIQUE (client_id, username, message_id)
);
CREATE INDEX idx_slskd_challenges_status ON slskd_challenges(status);

CREATE TABLE slskd_gated_peers (
    client_id TEXT NOT NULL,
    username_lower TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('gated','unlocked')),
    until TEXT NOT NULL,                 -- ISO-8601 UTC; the state lapses after this
    updated_at TEXT NOT NULL,
    PRIMARY KEY (client_id, username_lower)
);

CREATE TABLE health_checks (
    check_key TEXT PRIMARY KEY,          -- e.g. 'indexer:<id>', 'client:<id>', 'media_server', 'disk:<path>'
    kind TEXT NOT NULL,                  -- indexer | download_client | media_server | disk
    label TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'ok' CHECK (state IN ('ok','warning','error')),
    message TEXT,
    failing_since TEXT,
    last_checked_at TEXT NOT NULL,
    notified_state TEXT,                 -- last state a notification went out for: 'error' | 'ok' | NULL
    notified_at TEXT
);

CREATE TABLE health_item_alerts (
    event TEXT NOT NULL,
    ref TEXT NOT NULL,                   -- active_downloads.id
    notified_at TEXT NOT NULL,
    PRIMARY KEY (event, ref)
);

CREATE TABLE exclusions (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('artist','album','track')),
    mbid TEXT,
    artist_name TEXT NOT NULL,
    title TEXT,
    match_key TEXT NOT NULL,
    reason TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
);

CREATE TABLE pack_releases (
    id TEXT PRIMARY KEY,
    indexer_id TEXT NOT NULL REFERENCES indexers(id) ON DELETE CASCADE,
    guid TEXT NOT NULL,
    title TEXT NOT NULL,
    download_url TEXT,
    magnet_url TEXT,
    info_hash TEXT,
    size_bytes INTEGER,
    seeders INTEGER,
    published_at TEXT,
    file_count INTEGER NOT NULL DEFAULT 0,
    scan_status TEXT NOT NULL DEFAULT 'pending' CHECK (scan_status IN ('pending','scanned','failed','skipped')),
    scan_error TEXT,
    scanned_at TEXT,
    created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
);

CREATE TABLE pack_files (
    pack_id TEXT NOT NULL REFERENCES pack_releases(id) ON DELETE CASCADE,
    file_index INTEGER NOT NULL,
    path TEXT NOT NULL,
    size_bytes INTEGER,
    ext TEXT,
    parsed_artist TEXT,
    parsed_title TEXT,
    PRIMARY KEY (pack_id, file_index)
);

CREATE TABLE slskd_peer_strikes (
    strike_key TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    strikes INTEGER NOT NULL DEFAULT 0,
    last_reason TEXT,
    first_strike_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
    last_strike_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
    retry_after TEXT
);

CREATE TABLE slskd_user_stats (
    username_lower TEXT PRIMARY KEY,
    attempts INTEGER NOT NULL DEFAULT 0,
    successes INTEGER NOT NULL DEFAULT 0,
    window_started_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
);

CREATE TABLE slskd_pinned_sources (
    release_id TEXT PRIMARY KEY,
    track_id TEXT REFERENCES library_tracks(id) ON DELETE CASCADE,
    album_id TEXT,
    request_id TEXT,
    username TEXT NOT NULL,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    artist TEXT,
    quality TEXT,
    score INTEGER NOT NULL DEFAULT 0,
    strikes INTEGER NOT NULL DEFAULT 0,
    retry_after TEXT,
    last_tried_at TEXT,
    created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
);

CREATE INDEX idx_blocklist_hash ON download_blocklist(info_hash);
CREATE INDEX idx_blocklist_title ON download_blocklist(source_title);
CREATE INDEX idx_blocklist_guid ON download_blocklist(release_guid);
CREATE INDEX idx_slskd_strikes_user ON slskd_peer_strikes(username);
CREATE INDEX idx_slskd_pins_track ON slskd_pinned_sources(track_id);
CREATE INDEX idx_slskd_pins_retry ON slskd_pinned_sources(retry_after);
CREATE INDEX idx_active_downloads_track ON active_downloads(track_id);
CREATE INDEX idx_active_downloads_album ON active_downloads(album_id);
CREATE INDEX idx_active_downloads_request ON active_downloads(request_id);
CREATE INDEX idx_lib_artists_mbid ON library_artists(mbid);
CREATE INDEX idx_lib_albums_mb_rg ON library_albums(mb_release_group_id);
CREATE INDEX idx_lib_tracks_mb_rec ON library_tracks(mb_recording_id);
CREATE INDEX idx_lib_collections_clean_name ON library_collections(clean_name);
CREATE INDEX idx_lib_artists_begin_year ON library_artists(begin_year);
CREATE INDEX idx_lib_artists_popularity ON library_artists(popularity);
CREATE INDEX idx_lib_artists_fame ON library_artists(fame);
CREATE INDEX idx_system_events_created_at ON system_events (created_at DESC);
CREATE INDEX idx_system_events_type ON system_events (event_type);
CREATE INDEX idx_lib_artists_monitored ON library_artists(monitored);
CREATE UNIQUE INDEX idx_media_servers_login ON media_servers(is_login) WHERE is_login = 1;
CREATE INDEX idx_plex_registry_adopted ON plex_playlist_registry(trackseerr_playlist_id);
CREATE INDEX idx_user_listens_lookup ON user_listens(user_id, played_at DESC);
CREATE INDEX idx_user_listens_artist ON user_listens(user_id, artist);
CREATE INDEX idx_user_listens_pending ON user_listens(lastfm_status, listenbrainz_status);
CREATE INDEX idx_tailored_mix_user ON tailored_mix_configs(user_id);
CREATE INDEX idx_internal_nonces_seen_at ON internal_nonces(seen_at);
CREATE INDEX idx_user_invites_user ON user_invites(user_id, purpose);
CREATE INDEX idx_login_attempts ON login_attempts(key, attempted_at);
CREATE INDEX idx_requests_batch ON music_requests(user_id, batch_kind, batch_id);
CREATE INDEX idx_music_requests_status_catalog_seeded_at ON music_requests(status, catalog_seeded_at);
CREATE INDEX idx_login_attempts_at ON login_attempts(attempted_at);
CREATE INDEX idx_download_history_created ON download_history(created_at);
CREATE INDEX idx_download_history_event ON download_history(event, created_at);
CREATE INDEX idx_download_history_download ON download_history(download_id);
CREATE INDEX idx_download_history_event_req ON download_history(event, request_id);
CREATE INDEX idx_download_history_event_track ON download_history(event, track_id);
CREATE INDEX idx_download_history_event_album ON download_history(event, album_id);
CREATE INDEX idx_active_downloads_created ON active_downloads(created_at);
CREATE INDEX idx_blocklist_created ON download_blocklist(created_at);
CREATE INDEX idx_lib_tracks_monitored ON library_tracks(monitored);
CREATE INDEX idx_lib_tracks_owned_album ON library_tracks(album_id) WHERE has_file = 1;
CREATE INDEX idx_lib_artists_sort_name ON library_artists(sort_name, id);
CREATE INDEX idx_lib_artists_monitored_id ON library_artists(monitored, id);
CREATE INDEX idx_lib_albums_sort_title ON library_albums(sort_title, id);
CREATE INDEX idx_lib_tracks_sort_title ON library_tracks(sort_title, id);
CREATE INDEX idx_lib_artists_created ON library_artists(created_at);
CREATE INDEX idx_lib_albums_created ON library_albums(created_at);
CREATE INDEX idx_lib_albums_monitored ON library_albums(monitored);
CREATE INDEX idx_lib_albums_monitored_id ON library_albums(monitored, id);
CREATE INDEX idx_lib_albums_date_key ON library_albums(NULLIF(COALESCE(NULLIF(release_date, ''), CAST(year AS TEXT)), ''));
CREATE INDEX idx_lib_tracks_created ON library_tracks(created_at);
CREATE INDEX idx_import_list_items_list_status ON import_list_items(list_id, status);
CREATE INDEX idx_lib_files_track_cutoff ON library_files(track_id, cutoff_met, id);
CREATE UNIQUE INDEX idx_delay_profiles_default ON delay_profiles(is_default) WHERE is_default = 1;
CREATE INDEX idx_pending_releases_release_at ON pending_releases(release_at);
CREATE INDEX idx_lib_health_findings_group ON library_health_findings(group_key);
CREATE UNIQUE INDEX idx_artist_links_library ON artist_links(library_artist_id) WHERE library_artist_id IS NOT NULL;
CREATE UNIQUE INDEX idx_artist_links_discovery ON artist_links(discovery_id) WHERE discovery_id IS NOT NULL;
CREATE INDEX idx_issue_comments_issue ON issue_comments(issue_id, created_at);
CREATE INDEX IF NOT EXISTS idx_media_issues_track ON media_issues(track_id);
CREATE INDEX idx_media_issues_album ON media_issues(album_id);
CREATE INDEX IF NOT EXISTS idx_media_rating_flags_issue ON media_rating_flags(issue_id);
CREATE INDEX idx_item_events_track ON item_events(track_id, created_at);
CREATE INDEX idx_item_events_album ON item_events(album_id, created_at);
CREATE INDEX idx_item_events_artist ON item_events(artist_id, created_at);
CREATE INDEX idx_item_events_request ON item_events(request_id);
CREATE INDEX idx_artist_tags_tag ON artist_tags(tag_id);
CREATE INDEX idx_task_runs_task_started ON task_runs(task_id, started_at);
CREATE INDEX idx_notification_channels_owner ON notification_channels(owner_user_id);
CREATE INDEX idx_user_notifications_user_read ON user_notifications(user_id, read_at);
CREATE INDEX idx_user_notifications_user_created ON user_notifications(user_id, created_at);
CREATE INDEX idx_web_push_subs_user ON web_push_subscriptions(user_id);
CREATE INDEX idx_mb_cache_expires ON mb_metadata_cache(expires_at);
CREATE INDEX idx_mb_cache_kind ON mb_metadata_cache(kind);
CREATE INDEX idx_mb_redirects_new ON mb_id_redirects(new_id);
CREATE INDEX IF NOT EXISTS idx_lib_tracks_hf_title ON library_tracks(has_file, sort_title, id);
CREATE INDEX IF NOT EXISTS idx_lib_tracks_hf_created ON library_tracks(has_file, created_at, id);
CREATE INDEX IF NOT EXISTS idx_lib_tracks_hf_artist_v2 ON library_tracks(has_file, artist_sort, album_date, album_sort, album_id, disc_number, track_number, id);
CREATE INDEX IF NOT EXISTS idx_lib_tracks_hf_album_v2 ON library_tracks(has_file, album_sort, album_id, disc_number, track_number, id);
CREATE INDEX IF NOT EXISTS idx_lib_tracks_hf_date_v2 ON library_tracks(has_file, album_date, album_sort, album_id, disc_number, track_number, id);
CREATE INDEX IF NOT EXISTS idx_lib_tracks_hf_duration ON library_tracks(has_file, duration_seconds, id);
CREATE INDEX IF NOT EXISTS idx_lib_tracks_hf_size ON library_tracks(has_file, max_size_bytes, id);
CREATE INDEX IF NOT EXISTS idx_lib_tracks_created_id ON library_tracks(created_at, id);
CREATE UNIQUE INDEX idx_exclusions_scope_key ON exclusions(scope, match_key);
CREATE INDEX idx_exclusions_scope_mbid ON exclusions(scope, mbid);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pack_releases_indexer_guid ON pack_releases(indexer_id, guid);
CREATE INDEX IF NOT EXISTS idx_pack_releases_status ON pack_releases(scan_status);
CREATE VIRTUAL TABLE IF NOT EXISTS pack_files_fts USING fts5(search, pack_id UNINDEXED, file_index UNINDEXED, tokenize = 'unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS library_tracks_fts USING fts5(clean, raw, content='', contentless_delete=1, tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS trg_lib_tracks_ai AFTER INSERT ON library_tracks
BEGIN
    UPDATE library_tracks SET artist_sort = COALESCE((SELECT sort_name FROM library_artists WHERE id = library_tracks.artist_id), ''), album_sort = COALESCE((SELECT sort_title FROM library_albums WHERE id = library_tracks.album_id), ''), album_date = (SELECT COALESCE(NULLIF(release_date, ''), CAST(year AS TEXT)) FROM library_albums WHERE id = library_tracks.album_id) WHERE rowid = NEW.rowid;
    INSERT INTO library_tracks_fts(rowid, clean, raw) SELECT t.rowid, t.search_clean || char(31) || COALESCE(al.search_clean, '') || char(31) || COALESCE(ar.search_clean, ''), t.search_text || char(31) || COALESCE(al.search_text, '') || char(31) || COALESCE(ar.search_text, '') FROM library_tracks t LEFT JOIN library_albums al ON al.id = t.album_id LEFT JOIN library_artists ar ON ar.id = t.artist_id WHERE t.rowid = NEW.rowid;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_tracks_au
AFTER UPDATE OF album_id, artist_id, search_text, search_clean ON library_tracks
WHEN OLD.album_id IS NOT NEW.album_id OR OLD.artist_id IS NOT NEW.artist_id OR OLD.search_text IS NOT NEW.search_text OR OLD.search_clean IS NOT NEW.search_clean
BEGIN
    UPDATE library_tracks SET artist_sort = COALESCE((SELECT sort_name FROM library_artists WHERE id = library_tracks.artist_id), ''), album_sort = COALESCE((SELECT sort_title FROM library_albums WHERE id = library_tracks.album_id), ''), album_date = (SELECT COALESCE(NULLIF(release_date, ''), CAST(year AS TEXT)) FROM library_albums WHERE id = library_tracks.album_id) WHERE rowid = NEW.rowid;
    DELETE FROM library_tracks_fts WHERE rowid = NEW.rowid;
    INSERT INTO library_tracks_fts(rowid, clean, raw) SELECT t.rowid, t.search_clean || char(31) || COALESCE(al.search_clean, '') || char(31) || COALESCE(ar.search_clean, ''), t.search_text || char(31) || COALESCE(al.search_text, '') || char(31) || COALESCE(ar.search_text, '') FROM library_tracks t LEFT JOIN library_albums al ON al.id = t.album_id LEFT JOIN library_artists ar ON ar.id = t.artist_id WHERE t.rowid = NEW.rowid;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_tracks_ad AFTER DELETE ON library_tracks
BEGIN
    DELETE FROM library_tracks_fts WHERE rowid = OLD.rowid;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_albums_au_sort
AFTER UPDATE OF sort_title, release_date, year ON library_albums
WHEN OLD.sort_title IS NOT NEW.sort_title OR OLD.release_date IS NOT NEW.release_date OR OLD.year IS NOT NEW.year
BEGIN
    UPDATE library_tracks SET album_sort = COALESCE(NEW.sort_title, ''),
        album_date = COALESCE(NULLIF(NEW.release_date, ''), CAST(NEW.year AS TEXT))
    WHERE album_id = NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_albums_au_text
AFTER UPDATE OF search_text, search_clean ON library_albums
WHEN OLD.search_text IS NOT NEW.search_text OR OLD.search_clean IS NOT NEW.search_clean
BEGIN
    DELETE FROM library_tracks_fts WHERE rowid IN (SELECT rowid FROM library_tracks WHERE album_id = NEW.id);
    INSERT INTO library_tracks_fts(rowid, clean, raw) SELECT t.rowid, t.search_clean || char(31) || COALESCE(al.search_clean, '') || char(31) || COALESCE(ar.search_clean, ''), t.search_text || char(31) || COALESCE(al.search_text, '') || char(31) || COALESCE(ar.search_text, '') FROM library_tracks t LEFT JOIN library_albums al ON al.id = t.album_id LEFT JOIN library_artists ar ON ar.id = t.artist_id WHERE t.album_id = NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_artists_au_sort
AFTER UPDATE OF sort_name ON library_artists
WHEN OLD.sort_name IS NOT NEW.sort_name
BEGIN
    UPDATE library_tracks SET artist_sort = COALESCE(NEW.sort_name, '') WHERE artist_id = NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_artists_au_text
AFTER UPDATE OF search_text, search_clean ON library_artists
WHEN OLD.search_text IS NOT NEW.search_text OR OLD.search_clean IS NOT NEW.search_clean
BEGIN
    DELETE FROM library_tracks_fts WHERE rowid IN (SELECT rowid FROM library_tracks WHERE artist_id = NEW.id);
    INSERT INTO library_tracks_fts(rowid, clean, raw) SELECT t.rowid, t.search_clean || char(31) || COALESCE(al.search_clean, '') || char(31) || COALESCE(ar.search_clean, ''), t.search_text || char(31) || COALESCE(al.search_text, '') || char(31) || COALESCE(ar.search_text, '') FROM library_tracks t LEFT JOIN library_albums al ON al.id = t.album_id LEFT JOIN library_artists ar ON ar.id = t.artist_id WHERE t.artist_id = NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_files_ai AFTER INSERT ON library_files
BEGIN
    UPDATE library_tracks SET has_file = 1,
        max_size_bytes = (SELECT MAX(size_bytes) FROM library_files WHERE track_id = NEW.track_id)
    WHERE id = NEW.track_id;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_files_ad AFTER DELETE ON library_files
BEGIN
    UPDATE library_tracks SET has_file = EXISTS (SELECT 1 FROM library_files WHERE track_id = OLD.track_id), max_size_bytes = (SELECT MAX(size_bytes) FROM library_files WHERE track_id = OLD.track_id) WHERE id = OLD.track_id;
END;
CREATE TRIGGER IF NOT EXISTS trg_lib_files_au
AFTER UPDATE OF track_id, size_bytes ON library_files
WHEN OLD.track_id IS NOT NEW.track_id OR OLD.size_bytes IS NOT NEW.size_bytes
BEGIN
    UPDATE library_tracks SET has_file = EXISTS (SELECT 1 FROM library_files WHERE track_id = NEW.track_id), max_size_bytes = (SELECT MAX(size_bytes) FROM library_files WHERE track_id = NEW.track_id) WHERE id = NEW.track_id;
    UPDATE library_tracks SET has_file = EXISTS (SELECT 1 FROM library_files WHERE track_id = OLD.track_id), max_size_bytes = (SELECT MAX(size_bytes) FROM library_files WHERE track_id = OLD.track_id) WHERE id = OLD.track_id;
END;
CREATE TABLE library_merge_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_album_id TEXT NOT NULL REFERENCES library_albums(id) ON DELETE CASCADE,
                holder_album_id TEXT NOT NULL REFERENCES library_albums(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                dismissed INTEGER NOT NULL DEFAULT 0,
                detected_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE(source_album_id, holder_album_id)
            );
CREATE INDEX idx_merge_conflicts_source ON library_merge_conflicts(source_album_id);
CREATE TABLE library_match_suggestions (
                album_id TEXT PRIMARY KEY REFERENCES library_albums(id) ON DELETE CASCADE,
                candidate_json TEXT NOT NULL,
                confidence INTEGER NOT NULL,
                files_found INTEGER NOT NULL,
                file_count INTEGER NOT NULL,
                computed_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            );
CREATE TABLE for_me_snapshots (
                user_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                built_at TEXT NOT NULL
            );
CREATE TABLE discover_row_prefs (
                user_id TEXT NOT NULL,
                row_key TEXT NOT NULL,
                position INTEGER NOT NULL,
                hidden INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, row_key)
            );
CREATE TABLE server_item_ids (
                server_key TEXT NOT NULL,
                entity TEXT NOT NULL CHECK (entity IN ('track', 'album', 'artist')),
                library_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                file_tail TEXT NOT NULL DEFAULT '',
                verified_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (server_key, entity, library_id)
            );
CREATE INDEX idx_server_item_ids_item ON server_item_ids(server_key, item_id);
CREATE TABLE favorite_artist_ratings_sent (user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE, clean_name TEXT NOT NULL, item_id TEXT NOT NULL DEFAULT '', rating INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL CHECK (status IN ('sent','not_on_server','no_account','failed')), detail TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), PRIMARY KEY (user_id, server_id, clean_name));
