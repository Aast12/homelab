# Verify the local uploads referenced by Sure's database snapshot before publishing it.
require "digest"
require "rubygems/package"
require "zlib"

bundle = ARGV.fetch(0)
expected = {}
complete = false
IO.popen(["pg_restore", "--data-only", "--schema=public", "--table=active_storage_blobs",
          "--file=-", File.join(bundle, "db.dump")]) do |sql|
  sql.each_line do |line|
    header = line.match(/\ACOPY public\.active_storage_blobs \(([^)]+)\) FROM stdin;$/)
    next unless header

    columns = header[1].split(", ")
    indexes = %w[key byte_size checksum].map { |name| columns.index(name) || abort("Missing blob column #{name}") }
    sql.each_line do |row|
      if row.chomp == '\.'
        complete = true
        break
      end
      key, size, checksum = row.chomp.split("\t", -1).values_at(*indexes)
      path = "#{key[0, 2]}/#{key[2, 2]}/#{key}"
      expected[path] = [Integer(size), checksum]
    end
  end
end
abort "Could not read the blob table from the database dump" unless $?.success? && complete

Zlib::GzipReader.open(File.join(bundle, "storage.tar.gz")) do |storage|
  Gem::Package::TarReader.new(storage).each do |entry|
    next unless entry.file?
    blob = expected.delete(entry.full_name.delete_prefix("./"))
    next unless blob

    size, checksum = blob
    abort "Archived upload has the wrong size" unless entry.header.size == size
    next if checksum == '\N' # Rails permits blobs without a checksum.
    digest = Digest::MD5.new
    digest << entry.read(64 * 1024) until entry.eof?
    abort "Archived upload has the wrong checksum" unless digest.base64digest == checksum
  end
end
abort "Backup is missing #{expected.length} referenced upload(s)" unless expected.empty?
