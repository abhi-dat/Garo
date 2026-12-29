type MatchPageProps = {
  params: Promise<{
    seriesId: string;
    gameId: string;
  }>;
};

export default async function MatchPage({ params }: MatchPageProps) {
  const { seriesId, gameId } = await params;

  return (
    <main>
      Match review scaffold: series {seriesId}, game {gameId}
    </main>
  );
}
