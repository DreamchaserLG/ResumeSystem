ALTER TABLE ftp_catalog_file DROP CONSTRAINT ftp_catalog_file_folder_path_fkey,
    ADD CONSTRAINT ftp_catalog_file_folder_path_fkey
    FOREIGN KEY(folder_path) REFERENCES ftp_catalog_folder(path) ON UPDATE CASCADE;
